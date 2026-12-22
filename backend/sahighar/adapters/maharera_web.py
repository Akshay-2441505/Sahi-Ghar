"""Adapter that reads MahaRERA's public pages politely (maharera.maharashtra.gov.in).

Never touches the CAPTCHA-gated project detail app on the second host. All network access goes through a
PoliteFetcher, which stops the crawl on any refusal or CAPTCHA. A crawl runs in phases:
  0. two one-page notice lists the regulator publishes: projects kept in abeyance (lapse of completion date) and
     NCLT projects, each keyed by registration number;
  1. project lists for the chosen pincodes (10 projects per page);
  2. each builder found in phase 1: their whole portfolio (a builder's record only means something if all their
     projects are in), via the promoter search;
  3. the complaint report index (the site's name filter needs a form POST, so the whole index is read once, about
     540 pages, and reused: free once stored);
  4. builder by builder, largest portfolio first, everything about that builder: the registration and extension
     certificates of each of its projects (they hold the original and extended end dates), its registration
     application, and its complaint page. A run that stops early therefore leaves whole builders finished, not
     every builder half done.
Each fetched page is one RawDoc, so every number links to the stored page it came from.
"""
import json
from math import ceil
from typing import Callable, Iterable
from urllib.parse import parse_qs, quote, urlparse

from sahighar.adapters.application import CONTENT_TYPE as APPLICATION_CONTENT_TYPE
from sahighar.adapters.application import extract_application_from_html, parse_application
from sahighar.adapters.base import (
    ComplaintRec, ParsedRecords, ProjectFlagRec, ProjectRec, PromoterRec, RawDoc, complaint_stage,
)
from sahighar.adapters.maharera_pages import (
    ProjectCard, parse_abeyance_list, parse_certificate, parse_complaint_detail, parse_complaint_list, parse_nclt_list,
    parse_project_list, promoter_ref,
)
from sahighar.adapters.polite import FetchError
from sahighar.adapters.tabular import parse_month
from sahighar.util import utcnow

# The site moved to www. in late 2026 and redirects its old addresses there. Pages keep their old address as their
# identity in the database (so nothing is stored twice, and source links still open); only the fetch uses the new one.
BASE = "https://maharera.maharashtra.gov.in"
LIVE = "https://www.maharera.maharashtra.gov.in"


def list_url(pincode: str, page: int) -> str:
    return (f"{BASE}/projects-search-result?project_name=&project_location={quote(pincode, safe='')}"
            f"&project_completion_date=&project_state=27&project_district=0&carpetAreas=&completionPercentages="
            f"&project_division=&page={page}&op=")


def promoter_list_url(name: str, page: int) -> str:
    # the promoter search box is named promoters_name (plural); the promoter_name in the site's own paging links is ignored
    return f"{BASE}/promoters-search-result?promoters_name={quote(name, safe='')}&promoter_location=&page={page}&op="


ABEYANCE_URL = f"{BASE}/due-lapse-completion-date"
NCLT_URL = f"{BASE}/nclt-projects"


def certificate_url(cert_id: str, flag: str) -> str:
    return f"{BASE}/project-document?id={cert_id}&type={flag}"


def complaint_list_page_url(page: int) -> str:
    return (f"{BASE}/promoter-complaint-report?promoter_complaint_division=0&promoter_complaint_district=0"
            f"&promoter_complaint_name=&page={page}&op=")


def complaint_detail_url(promoter_id: str) -> str:
    return f"{BASE}/promoter-complaint-view-data?promoter_id={promoter_id}"


def _text(doc: RawDoc) -> str:
    return doc.data.decode("utf-8", errors="replace")


class MahaReraWebAdapter:
    state = "MH"
    origin = "maharera-web"

    def __init__(self, fetcher, pincodes: list[str] | None = None, is_fresh: Callable[[str], bool] = lambda url: False,
                 max_list_pages: int | None = None, max_promoter_pages: int = 20, max_complaint_pages: int | None = None,
                 stored: Callable[[str], bytes | None] = lambda url: None):
        """pincodes: seed the crawl with these (None = all of Maharashtra, about 4,900 list pages).
        is_fresh(url): True if that certificate or complaint page is already stored and recent (it is then not fetched).
        stored(url): the stored bytes of a recent list or complaint report page, or None (used for planning, not re-fetched).
        max_list_pages / max_promoter_pages / max_complaint_pages: caps, for trial runs."""
        self.fetcher, self.pincodes, self.is_fresh, self.stored = fetcher, pincodes, is_fresh, stored
        self.max_list_pages, self.max_promoter_pages = max_list_pages, max_promoter_pages
        self.max_complaint_pages = max_complaint_pages
        self.skipped: list[str] = []  # pages that could not be fetched (not found, server error); reported by the CLI
        self._complaint_ids: dict[str, list[str]] = {}
        self.complaint_index_complete = False  # True once the WHOLE complaint index has been read (or reused)

    def _get(self, url: str):
        return self.fetcher.get(url.replace(BASE, LIVE, 1))

    def _doc(self, url: str, kind: str) -> RawDoc:
        fetched = self._get(url)
        return RawDoc(self.origin, kind, url, utcnow(), fetched.content_type or "text/html", fetched.data)

    def _optional_doc(self, url: str, kind: str) -> RawDoc | None:
        """A page whose absence is not fatal. A block or budget stop still propagates."""
        try:
            return self._doc(url, kind)
        except FetchError as error:
            self.skipped.append(f"{url}: {error}")
            return None

    def _list_pages(self, url_for, kind: str, cap: int | None, cards: dict, promoters: dict, only: str | None):
        page, pages = 1, 1
        while page <= pages:
            url = url_for(page)
            data = self.stored(url)
            if data is None:
                doc = self._doc(url, kind)
                yield doc
                data = doc.data
            parsed = parse_project_list(data.decode("utf-8", errors="replace"))
            for card in parsed.cards:
                ref = promoter_ref(card.promoter_name)
                if only is None or ref == only:
                    cards.setdefault(card.reg_no, card)
                    promoters.setdefault(ref, card.promoter_name)
            if page == 1:
                pages = min(parsed.pages or 1, cap) if cap else (parsed.pages or 1)
            page += 1

    def _certificate(self, cert_id: str | None, flag: str, kind: str) -> RawDoc | None:
        url = certificate_url(cert_id, flag) if cert_id else None
        if url is None or self.is_fresh(url):
            return None
        return self._optional_doc(url, kind)

    application_tries = 3  # applications fetched per builder while looking for one whose PAN is not masked

    def _application(self, cards: list[ProjectCard], ref: str, name: str) -> RawDoc | None:
        """The builder's registration application, reduced at once to a small extract with identifiers tokenised.

        Oldest project first: newer applications show PANs masked (xxxxxx1234), which identify nobody, so up to
        `application_tries` are tried until one has a usable PAN (else the last readable one is kept). The document also
        holds bank, phone, email and Aadhaar details and is about 1.6 MB, so the raw page is never stored: the extract
        is (see adapters/application.py). `cards` must be sorted oldest first."""
        candidates = cards[:self.application_tries]
        urls = [certificate_url(c.cert_id, "DocProjectHSMViewCert") for c in candidates]
        if any(self.is_fresh(u) for u in urls):
            return None  # this builder's application is already stored
        best = None
        for card, url in zip(candidates, urls):
            try:
                extract = extract_application_from_html(self._get(url).data.decode("utf-8", errors="replace"))
            except (FetchError, ValueError) as error:  # not found, or an unreadable layout: report it, keep crawling
                self.skipped.append(f"{url}: {error}")
                continue
            if extract is None:
                continue
            best = (extract, url, card)
            if extract["pan"]:
                break
        if best is None:
            return None
        extract, url, card = best
        extract |= {"promoter_ref": ref, "promoter_name": name, "reg_no": card.reg_no}
        return RawDoc(self.origin, "application", url, utcnow(), APPLICATION_CONTENT_TYPE, json.dumps(extract, sort_keys=True).encode())

    @staticmethod
    def _is_complete(doc: RawDoc) -> bool:
        try:
            cert = parse_certificate(_text(doc))
        except Exception:
            return False  # a broken certificate is reported when it is parsed, not here
        return bool(cert and cert.complete)

    def _complaint_index(self):
        """Yield the complaint report pages (from the site, or reused from storage) and remember each promoter's ids."""
        ids: dict[str, list[str]] = {}
        page, pages, full = 1, 1, 1
        self.complaint_index_complete = False
        while page <= pages:
            url = complaint_list_page_url(page)
            data = self.stored(url)
            if data is None:
                doc = self._doc(url, "complaint_list")
                yield doc
                data = doc.data
            parsed = parse_complaint_list(data.decode("utf-8", errors="replace"))
            for row in parsed.rows:
                ids.setdefault(promoter_ref(row.name), []).append(row.promoter_id)
            if page == 1:
                full = ceil(parsed.total / 10) if parsed.total else 1
                pages = min(full, self.max_complaint_pages) if self.max_complaint_pages else full
            page += 1
        self._complaint_ids = ids
        self.complaint_index_complete = pages == full  # False if capped; an interrupted scan never reaches this line

    def discover(self) -> Iterable[RawDoc]:
        cards: dict[str, ProjectCard] = {}
        promoters: dict[str, str] = {}
        for url, kind in ((ABEYANCE_URL, "status_abeyance"), (NCLT_URL, "status_nclt")):
            if doc := self._optional_doc(url, kind):
                yield doc
        for pincode in self.pincodes or [""]:
            yield from self._list_pages(lambda n: list_url(pincode, n), "project_list", self.max_list_pages, cards, promoters, None)
        for ref, name in list(promoters.items()):
            yield from self._list_pages(lambda n: promoter_list_url(name, n), "promoter_list", self.max_promoter_pages,
                                        cards, promoters, ref)
        yield from self._complaint_index()
        by_builder: dict[str, list[ProjectCard]] = {}
        for card in cards.values():
            by_builder.setdefault(promoter_ref(card.promoter_name), []).append(card)
        for ref, builder_cards in sorted(by_builder.items(), key=lambda item: (-len(item[1]), item[0])):
            for card in sorted(builder_cards, key=lambda c: c.reg_no):
                registration = self._certificate(card.cert_id, "DocProjectCert", "registration_certificate")
                if registration:
                    yield registration
                if not (registration and self._is_complete(registration)):  # a newer certificate already holds the extension
                    extension = self._certificate(card.ext_cert_id, "DocProjectExtCert", "extension_certificate")
                    if extension:
                        yield extension
            with_id = sorted((c for c in builder_cards if c.cert_id), key=lambda c: int(c.cert_id))  # oldest project first
            if with_id and (doc := self._application(with_id, ref, promoters.get(ref) or with_id[0].promoter_name)):
                yield doc
            for promoter_id in self._complaint_ids.get(ref, []):
                url = complaint_detail_url(promoter_id)
                if not self.is_fresh(url) and (doc := self._optional_doc(url, "complaints")):
                    yield doc

    def parse(self, doc: RawDoc) -> ParsedRecords:
        text = _text(doc)
        if doc.kind in ("project_list", "promoter_list"):
            cards = parse_project_list(text).cards
            if doc.kind == "promoter_list":  # the search also returns similarly named builders: keep only the asked-for one
                query = parse_qs(urlparse(doc.url).query)  # pages stored before the fix used the old promoter_name parameter
                target = promoter_ref((query.get("promoters_name") or query["promoter_name"])[0])
                cards = [c for c in cards if promoter_ref(c.promoter_name) == target]
            return ParsedRecords(
                promoters=list({promoter_ref(c.promoter_name): PromoterRec(promoter_ref(c.promoter_name), c.promoter_name)
                                for c in cards}.values()),
                projects=[ProjectRec(c.reg_no, promoter_ref(c.promoter_name), c.name, city=c.district or None) for c in cards])
        if doc.kind in ("registration_certificate", "extension_certificate"):
            cert = parse_certificate(text)
            if cert is None:  # "No Record Found", or a JSON error where the PDF should be
                return ParsedRecords()
            extended = cert.current_end if cert.current_end and (cert.original_end is None or cert.current_end > cert.original_end) else None
            history = [{"label": label, "revised_end": revised.isoformat()} for label, revised in cert.extensions] or None
            return ParsedRecords(projects=[ProjectRec(cert.reg_no, None, None, registration_end=cert.original_end,
                                                      extended_end=extended, extension_history=history)])
        if doc.kind == "status_abeyance":
            return ParsedRecords(project_flags=[
                ProjectFlagRec(r.reg_no, "abeyance", {"promoter_name": r.promoter_name, "project_name": r.project_name, "district": r.district},
                               promoter_ref(r.promoter_name)) for r in parse_abeyance_list(text)])
        if doc.kind == "status_nclt":
            return ParsedRecords(project_flags=[
                ProjectFlagRec(r.reg_no, "nclt", {
                    "promoter_name": r.promoter_name, "project_name": r.project_name, "district": r.district,
                    "status": r.status, "status_as_of": r.status_as_of.isoformat() if r.status_as_of else None,
                    "proposed_completion": r.proposed_completion.isoformat() if r.proposed_completion else None,
                    "form4_uploaded": r.form4_uploaded}, promoter_ref(r.promoter_name)) for r in parse_nclt_list(text)])
        if doc.kind == "application":
            return parse_application(json.loads(text))
        if doc.kind == "complaint_list":
            return ParsedRecords()  # kept as evidence of which promoter page to fetch
        if doc.kind == "complaints":
            return ParsedRecords(complaints=[
                ComplaintRec(r.complaint_no, promoter_ref(r.promoter_name), r.status, complaint_stage(r.status),
                             non_execution_applied=r.non_execution_applied, project_reg_no=r.project_no,
                             filed_year=r.year, filed_month=parse_month(r.month))
                for r in parse_complaint_detail(text)])
        raise ValueError(f"unknown document kind {doc.kind!r}")
