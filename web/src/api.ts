// 検索 API の型と呼び出し。
// ローカルは Python（azkims serve）、公開側は Vercel の Python 関数（同じハンドラ、DB は Turso）が同じ形式で返す。

export type Tab = 'match' | 'related' | 'ts' | 'maybe' | 'readout'
export type Sort = 'new' | 'old' | 'relevance'

export interface SearchTerm {
  surface: string
  reading: string
}

export interface Candidate {
  surface: string
  canonical: string
  distance: number
}

/** 表示テキストの断片。raw がある断片は補正箇所（raw = 字幕原文）。
 *  kind: 辞書で補正 / 補正候補 / AI修正（LLM の修正） */
export interface Segment {
  text: string
  raw?: string
  kind?: 'confirmed' | 'candidate' | 'ai'
}

export interface Hit {
  kind: 'caption' | 'timestamp'
  id: string
  video_id: string
  title: string
  upload_date: string | null
  sec: number
  ms: number
  timestamp: string
  url: string
  text: string
  text_raw: string
  label: string
  tier: number
  candidates: Candidate[]
  related_words: string[]
  quotes: string[]
  segments: Segment[]
}

/** 検索語がホロメン・ユニットの名前のとき。words は関連語タブの語ごとの件数（多い順）。 */
export interface RelatedInfo {
  tag: string
  words: { word: string; count: number }[]
}

export interface SearchResponse {
  terms: SearchTerm[]
  related: RelatedInfo | null
  counts: Record<Tab, number>
  /** 上限（新しい 1 万件）で数えるのを止めた件数。その件数は「以上」の意味（ISS-23） */
  capped: Tab[]
  tiers: Record<string, number>
  tab: Tab
  limit: number
  /** 続きを取るときに渡す位置。続きが無ければ null */
  cursor: string | null
  has_more: boolean
  hits: Hit[]
}

/** counts: false で取ったページ。件数・関連語・tier は数えないので null（最初の検索の値を使い続ける） */
export type SearchPage = Omit<SearchResponse, 'counts' | 'capped' | 'tiers'> & {
  counts: Record<Tab, number> | null
  capped: Tab[] | null
  tiers: Record<string, number> | null
}

/**
 * 件数の表示。上限で数えるのを止めた件数は、それより多くあり得るので + を付ける（ISS-23）。
 * 止めた件数の 0 は「新しい 1 万件の中には無い」だけなので、数字を出さない（空文字）
 */
export function countText(res: Pick<SearchResponse, 'counts' | 'capped'>, tab: Tab): string {
  const n = res.counts[tab]
  if (!res.capped.includes(tab)) return n.toLocaleString()
  return n ? `${n.toLocaleString()}+` : ''
}

export interface ContextUtterance {
  id: number
  start_ms: number
  text: string
  text_raw: string
  ai?: boolean // text が AI修正 を当てたもの
}

export interface Stats {
  streams: number
  utterances: number
  timestamp_entries: number
  date_from: string | null
  date_to: string | null
  built_at: string | null
}

export interface SearchParams {
  q: string
  tab: Tab
  word: string
  title: string
  from: string
  to: string
  sort: Sort
  exact: boolean
}

export class ApiError extends Error {}

function httpErrorMessage(status: number): string {
  if (status === 429) return 'アクセスが集中しています。少し時間をおいて試してください'
  if (status === 503 || status === 504) return 'サーバーが混雑しています。時間をおいて試してください'
  return `HTTP ${status}`
}

async function getJson<T>(
  path: string,
  params: Record<string, string | number>,
  signal?: AbortSignal,
): Promise<T> {
  const qs = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) {
    if (v !== '' && v !== undefined) qs.set(k, String(v))
  }
  const q = qs.toString()
  const url = q ? `${path}?${q}` : path
  const res = await fetch(url, signal ? { signal } : undefined)
  const fallback = httpErrorMessage(res.status)
  const body = await res.json().catch(() => ({ error: fallback }))
  if (!res.ok) throw new ApiError(body.error ?? fallback)
  return body as T
}

/** 検索。counts: false なら件数を数えない（読み取りがほぼ半分になる。さらに読み込む・タブの切り替え用） */
export function searchApi(
  params: SearchParams,
  {
    cursor = '',
    limit = 20,
    counts = true,
    signal,
  }: { cursor?: string; limit?: number; counts?: boolean; signal?: AbortSignal } = {},
): Promise<SearchPage> {
  const { exact, ...rest } = params
  return getJson('/api/search', { ...rest, exact: exact ? 1 : '', cursor, limit, counts: counts ? '' : 0 }, signal)
}

/** 件数を数えずに取ったページを、最初の検索の件数・関連語と合わせる */
export function withCounts(page: SearchPage, prev: SearchResponse): SearchResponse {
  return {
    ...page,
    counts: page.counts ?? prev.counts,
    capped: page.counts ? (page.capped ?? []) : prev.capped,
    related: page.counts ? page.related : prev.related,
    tiers: page.tiers ?? prev.tiers,
  }
}

export function contextApi(
  videoId: string,
  ms: number,
  signal?: AbortSignal,
): Promise<{ utterances: ContextUtterance[] }> {
  return getJson('/api/context', { video_id: videoId, ms }, signal)
}

export function statsApi(): Promise<Stats> {
  return getJson('/api/stats', {})
}

/** 「ホロメンから探す」の 1 人分。nickname は AZKi の字幕にいちばん多く出る呼び名か、決めた呼び名（これで検索する） */
export interface Member {
  name: string
  mark: string
  nickname: string
  count: number
}

/** 期生（1 行）。members は Member の name。白上フブキのように 2 つの期生に入る人もいる */
export interface MemberGroup {
  name: string
  members: string[]
}

/** members は 1 人 1 件。groups は期生の並び（2026-11-15 より前の build では空） */
export function membersApi(): Promise<{ members: Member[]; groups: MemberGroup[] }> {
  return getJson('/api/members', {})
}

/** 手元の serve（127.0.0.1）だけにある、字幕を手で直す機能（2026-11-12）。公開側には API が無い */
export function adminApi(): Promise<{ admin: boolean }> {
  return getJson('/api/admin', {})
}

export async function saveFixApi(id: string, text: string, note = ''): Promise<{ text: string; at: string }> {
  const res = await fetch('/api/admin/fix', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id, text, note }),
  })
  const body = await res.json().catch(() => ({ error: `HTTP ${res.status}` }))
  if (!res.ok) throw new ApiError(body.error ?? `HTTP ${res.status}`)
  return body
}
