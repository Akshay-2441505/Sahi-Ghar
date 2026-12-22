import { afterEach, expect, it, vi } from 'vitest'
import { getProject, searchProjects } from './api'

afterEach(() => vi.unstubAllGlobals())

it('retries after a failed load, then searches and opens projects from static files', async () => {
  const projects = [
      { id: 1, state: 'MH', name: 'Shree Heights', rera_reg_no: 'P52', city: null, promoter_name: 'Lodha', group: 7 },
      { id: 2, state: 'KA', name: '50% Towers', rera_reg_no: 'PRM/KA', city: null, promoter_name: 'Sobha', group: 8 },
  ]
  const files: Record<string, unknown> = {
    '/data/search.json': { projects },
    '/data/projects/0.json': { 1: projects[0], 2: projects[1] },
    '/data/groups/7.json': { schedule: [] },
  }
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, status: 500 })))
  await expect(searchProjects('shree')).rejects.toThrow('500')

  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: url in files, status: 404, json: async () => files[url] })))
  const ids = async (q: string) => (await searchProjects(q)).map((p) => p.id)
  expect(await ids('SHREE')).toEqual([1])
  expect(await ids('p52')).toEqual([1])
  expect(await ids('sobha')).toEqual([2])
  expect(await ids('50%')).toEqual([2])
  expect(await getProject('1')).toMatchObject({ project: { name: 'Shree Heights' }, schedule: [] })
  await expect(getProject('abc')).rejects.toThrow('Not found')
  await expect(getProject('99')).rejects.toThrow('Not found')
  await expect(getProject('2')).rejects.toThrow('Not found') // its group file is missing
})
