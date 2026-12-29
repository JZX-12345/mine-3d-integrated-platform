import { Vector3 } from 'three'

export type Position = [number, number, number]
export function toWorld([east, north, height]: Position) {
  return new Vector3(east, height, -north)
}

export interface Topic { id: string; name: string; unit: string; owner: string }
export interface Observation {
  id: string
  pos: Position
  value: number | null
  abnormal: boolean | null
}
export interface Snapshot {
  topic_id: string
  epoch: string
  demo: boolean
  unit: string
  source: string
  algorithm: string
  points: Observation[]
}
export interface Result { revision: string; data: Snapshot }
export interface Download { name: string; url: string }

export async function request<T>(path: string, signal: AbortSignal, payload?: object): Promise<T> {
  const response = await fetch('/api/' + path, {
    signal,
    ...(payload && {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  })
  const result = await response.json()
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '请求失败，请重试')
  return result
}
