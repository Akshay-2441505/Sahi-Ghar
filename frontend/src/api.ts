export type Source = { url: string; origin: string; fetched_at: string }

export type TopBuilder = { promoter_id: number; name: string; projects: number }

export type CoverageState = { state: string; name: string; area: string; projects: number; top_builders: TopBuilder[] }

export type Score = {
  overall: number | null
  schedule: {
    available: boolean
    reason: string | null
    score: number | null
    extended: number
    not_extended: number
    covid_only: number
    within_registration: number
    unknown: number
    median_months_extended: number | null
  }
  complaints: {
    available: boolean
    reason: string | null
    score: number | null
    total: number
    pending: number
    order_issued: number
    order_not_executed: number
    unresolved: number
    project_count: number
  }
  declared: {
    available: boolean
    reason: string | null
    score: number | null
    total: number
    on_or_before: number
    later: number
    median_months_later: number | null
  }
  progress: { available: boolean; reason: string | null; score: number | null }
  notices: { count: number }
}

export type DeclaredItem = {
  name: string
  project_type: string | null
  original_proposed_date: string
  actual_completion_date: string
  source_document_id: number
}

export type ScheduleItem = {
  project_id: number
  name: string
  rera_reg_no: string
  registration_end_date: string | null
  extended_end_date: string | null
  outcome: 'extended' | 'covid_only' | 'not_extended' | 'within_registration' | 'unknown'
  months_extended: number | null
  covid_months: number | null
  source_document_id: number
}

export type ComplaintItem = {
  complaint_ref: string
  status: string
  stage: 'order_issued' | 'pending' | 'other'
  non_execution_applied: boolean
  filed_year: number | null
  filed_month: number | null
  order_url: string | null
  source_document_id: number
}

export type StatusNotice = {
  rera_reg_no: string
  project_name: string
  kind: 'abeyance' | 'nclt'
  detail: { status?: string; status_as_of?: string | null; district?: string } | null
  in_our_project_list: boolean
  source_document_id: number
}

export type RelatedItem = {
  promoter_id: number
  name: string
  evidence: { shared_count: number; same_address: boolean; name_similarity: number }
  source_document_id: number
}

export type ProjectPayload = {
  project: SearchResult
  data_as_of: string | null
  score_computed_at: string | null
  score: Score | null
  group_promoters: { promoter_id: number; name: string; source_document_id: number }[]
  group_basis: string | null
  schedule: ScheduleItem[]
  complaints: ComplaintItem[]
  status_lists_as_of: string | null
  status_notices: StatusNotice[]
  declared_history: DeclaredItem[]
  possibly_related: RelatedItem[]
  sources: Record<string, Source>
}

export type SearchResult = {
  id: number
  state: string
  name: string
  rera_reg_no: string
  city: string | null
  promoter_name: string
  group: number
}

// All data is static JSON built by `sahighar.cli export` and served from the CDN: no server or database to wake up.
const cache = new Map<string, Promise<unknown>>()

function get<T>(path: string): Promise<T> {
  let pending = cache.get(path) as Promise<T> | undefined
  if (!pending) {
    pending = fetch(`/data/${path}.json`).then((response) => {
      if (!response.ok) throw new Error(response.status === 404 ? 'Not found' : `Request failed (${response.status})`)
      return response.json()
    })
    pending.catch(() => cache.delete(path)) // a failed load can be retried
    cache.set(path, pending)
  }
  return pending
}

/** Every project, in search order. Called early (before anyone types) so the first search is instant. */
export const loadProjects = () => get<{ projects: SearchResult[] }>('search').then((r) => r.projects)

export async function searchProjects(q: string): Promise<SearchResult[]> {
  const needle = q.toLowerCase()
  const matches = (await loadProjects()).filter((p) =>
    [p.name, p.rera_reg_no, p.promoter_name].some((text) => text.toLowerCase().includes(needle)))
  return matches.slice(0, 25)
}

export async function getProject(id: string): Promise<ProjectPayload> {
  if (!/^\d+$/.test(id)) throw new Error('Not found')
  const project = (await get<Record<string, SearchResult>>(`projects/${Math.floor(Number(id) / 100)}`))[id]
  if (!project) throw new Error('Not found')
  return { project, ...(await get<Omit<ProjectPayload, 'project'>>(`groups/${project.group}`)) }
}

export const getCoverage = () => get<{ states: CoverageState[] }>('coverage').then((r) => r.states)
