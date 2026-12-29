export type Point3 = [number, number, number]
export type Point2 = [number, number]

export interface MineRoute {
  id: string
  name: string
  points: Point3[]
}

export interface MineSection {
  id: string
  route: string
  s: number
  width: number
  height: number
  pos: Point3
}

export interface MineTemp {
  id: string
  name: string
  temp: number
  abnormal: boolean
  pos: Point3
}

export interface SceneData {
  demo: boolean
  epoch: string
  portal: Point3
  routes: MineRoute[]
  sections: MineSection[]
  temps: MineTemp[]
}

export interface QueryFile {
  name: string
  url: string
}

export interface QueryResponse {
  answer: string
  targets: string[]
  files: QueryFile[]
  mode: string
}

export type ViewMode = '全景' | '地面' | '地下'
export type WorkMode = '三维' | '二维'
export type ActionKind = 'query' | 'map' | 'report'

export interface ProfilePoint {
  x: number
  y: number
  z: number
  distance: number
  index: number
}

export interface RouteProjection {
  x: number
  y: number
  distance: number
  along: number
  tangentX: number
  tangentY: number
  index: number
}

const PORTAL_IDS = new Set(['portal', '井口', '入口', '拱门', '地面拱门', 'gate', 'entrance'])

export function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value)
}

export function isPoint3(value: unknown): value is Point3 {
  return (
    Array.isArray(value) &&
    value.length >= 3 &&
    isFiniteNumber(value[0]) &&
    isFiniteNumber(value[1]) &&
    isFiniteNumber(value[2])
  )
}

export function validRoutePoints(route: Pick<MineRoute, 'points'> | null | undefined): Point3[] {
  if (!route || !Array.isArray(route.points)) return []
  return route.points.filter(isPoint3)
}

export function buildProfile(route: Pick<MineRoute, 'points'> | null | undefined): ProfilePoint[] {
  const points = validRoutePoints(route)
  const result: ProfilePoint[] = []
  let distance = 0
  let previous: Point3 | null = null

  points.forEach((point, index) => {
    if (previous) {
      distance += Math.hypot(point[0] - previous[0], point[1] - previous[1])
    }
    result.push({
      x: point[0],
      y: point[1],
      z: point[2],
      distance,
      index,
    })
    previous = point
  })

  return result
}

export function horizontalLength(route: Pick<MineRoute, 'points'> | null | undefined): number {
  const points = validRoutePoints(route)
  let total = 0
  for (let index = 1; index < points.length; index += 1) {
    const current = points[index]
    const previous = points[index - 1]
    if (current && previous) {
      total += Math.hypot(current[0] - previous[0], current[1] - previous[1])
    }
  }
  return total
}

export function verticalDelta(route: Pick<MineRoute, 'points'> | null | undefined): number {
  const points = validRoutePoints(route)
  if (points.length < 2) return 0
  return (points[points.length - 1]?.[2] ?? 0) - (points[0]?.[2] ?? 0)
}

export function projectPointToRoute(
  route: Pick<MineRoute, 'points'> | null | undefined,
  point: Point3 | Point2,
): RouteProjection | null {
  const points = validRoutePoints(route)
  if (points.length === 0) return null

  const px = point[0]
  const py = point[1]
  const first = points[0]
  if (!first) return null
  if (points.length === 1) {
    return {
      x: first[0],
      y: first[1],
      distance: Math.hypot(px - first[0], py - first[1]),
      along: 0,
      tangentX: 0,
      tangentY: 1,
      index: 0,
    }
  }

  let best: RouteProjection | null = null
  let alongBefore = 0

  for (let index = 0; index < points.length - 1; index += 1) {
    const start = points[index]
    const end = points[index + 1]
    if (!start || !end) continue
    const dx = end[0] - start[0]
    const dy = end[1] - start[1]
    const segmentLength = Math.hypot(dx, dy)
    const lengthSquared = dx * dx + dy * dy
    const t =
      lengthSquared > 0
        ? Math.min(1, Math.max(0, ((px - start[0]) * dx + (py - start[1]) * dy) / lengthSquared))
        : 0
    const qx = start[0] + dx * t
    const qy = start[1] + dy * t
    const distance = Math.hypot(px - qx, py - qy)

    if (!best || distance < best.distance) {
      best = {
        x: qx,
        y: qy,
        distance,
        along: alongBefore + segmentLength * t,
        tangentX: segmentLength > 0 ? dx / segmentLength : 0,
        tangentY: segmentLength > 0 ? dy / segmentLength : 1,
        index,
      }
    }
    alongBefore += segmentLength
  }

  return best
}

export function pointOnRouteAt(
  route: Pick<MineRoute, 'points'> | null | undefined,
  distance: number,
): { x: number; y: number; z: number; tangentX: number; tangentY: number } | null {
  const points = validRoutePoints(route)
  if (points.length === 0) return null
  if (points.length === 1) {
    const point = points[0]
    return point ? { x: point[0], y: point[1], z: point[2], tangentX: 0, tangentY: 1 } : null
  }
  let consumed = 0
  const target = Math.max(0, distance)
  for (let index = 0; index < points.length - 1; index += 1) {
    const start = points[index]
    const end = points[index + 1]
    if (!start || !end) continue
    const dx = end[0] - start[0]
    const dy = end[1] - start[1]
    const dz = end[2] - start[2]
    const length = Math.hypot(dx, dy)
    const isLast = index === points.length - 2
    if (consumed + length >= target || isLast) {
      const t = length > 0 ? Math.min(1, Math.max(0, (target - consumed) / length)) : 0
      return {
        x: start[0] + dx * t,
        y: start[1] + dy * t,
        z: start[2] + dz * t,
        tangentX: length > 0 ? dx / length : 0,
        tangentY: length > 0 ? dy / length : 1,
      }
    }
    consumed += length
  }
  return null
}

export function isPortalAlias(value: string): boolean {
  return PORTAL_IDS.has(value.trim().toLowerCase())
}

export function resolveSceneId(scene: SceneData | null, raw: string | number | null | undefined): string {
  const value = raw === null || raw === undefined ? '' : String(raw).trim()
  if (!value) return ''
  if (isPortalAlias(value)) return 'portal'
  if (!scene) return value

  const ids = [
    ...(scene.routes ?? []).map((item) => item.id),
    ...(scene.sections ?? []).map((item) => item.id),
    ...(scene.temps ?? []).map((item) => item.id),
  ]
  const exact = ids.find((id) => id === value)
  if (exact) return exact
  const lower = value.toLowerCase()
  return ids.find((id) => id.toLowerCase() === lower) ?? value
}

export function canonicalTargets(scene: SceneData | null, targets: string[]): string[] {
  const seen = new Set<string>()
  const result: string[] = []
  for (const target of targets) {
    const resolved = resolveSceneId(scene, target)
    if (resolved && !seen.has(resolved)) {
      seen.add(resolved)
      result.push(resolved)
    }
  }
  return result
}

export function formatNumber(value: number | null | undefined, digits = 1): string {
  if (!isFiniteNumber(value)) return '—'
  return value.toFixed(digits)
}

export function formatSigned(value: number | null | undefined, digits = 1): string {
  if (!isFiniteNumber(value)) return '—'
  const fixed = value.toFixed(digits)
  return value > 0 ? `+${fixed}` : fixed
}

export function niceStep(span: number, targetCount = 7): number {
  if (!isFiniteNumber(span) || span <= 0) return 1
  const rough = span / Math.max(1, targetCount)
  const magnitude = 10 ** Math.floor(Math.log10(rough))
  const normalized = rough / magnitude
  let step = 1
  if (normalized >= 7.5) step = 10
  else if (normalized >= 3.5) step = 5
  else if (normalized >= 1.5) step = 2
  return step * magnitude
}

export function fileExtension(name: string): string {
  const clean = name.split(/[?#]/)[0] ?? name
  const dot = clean.lastIndexOf('.')
  if (dot < 0 || dot === clean.length - 1) return '文件'
  return (clean.slice(dot + 1).toUpperCase().slice(0, 4) || '文件')
}

export function safeFileUrl(url: string): string {
  const trimmed = (url ?? '').trim()
  if (!trimmed) return '#'
  if (/^(https?:)?\/\//i.test(trimmed)) return trimmed
  if (trimmed.startsWith('/') || trimmed.startsWith('./') || trimmed.startsWith('../') || trimmed.startsWith('blob:')) {
    return trimmed
  }
  return '#'
}
