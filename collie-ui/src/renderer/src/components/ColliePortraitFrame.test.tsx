// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ColliePortraitFrame from './ColliePortraitFrame'

let host: HTMLDivElement
let root: ReturnType<typeof createRoot>
let frames: Map<number, FrameRequestCallback>
let images: Array<{ onload: (() => void) | null }>
let draw: ReturnType<typeof vi.fn>
beforeEach(() => {
  vi.stubGlobal('collie', undefined)
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  Object.defineProperty(document, 'hidden', { configurable: true, value: false })
  frames = new Map()
  images = []
  let id = 0
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frames.set(++id, cb); return id })
  vi.stubGlobal('cancelAnimationFrame', (key: number) => frames.delete(key))
  vi.stubGlobal('Image', class {
    onload = null
    onerror = null
    complete = true
    naturalWidth = 384
    naturalHeight = 384
    constructor() { images.push(this) }
  })
  draw = vi.fn()
  const ctx = new Proxy({ drawImage: draw, createRadialGradient: () => ({ addColorStop: vi.fn() }), getTransform: () => ({ a: 1 }), getImageData: () => ({ data: new Uint8ClampedArray(72 * 72 * 4) }) }, {
    get: (obj, key) => key in obj ? obj[key as keyof typeof obj] : vi.fn()
  })
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(ctx as unknown as CanvasRenderingContext2D)
  host = document.createElement('div')
  document.body.append(host)
  root = createRoot(host)
})
afterEach(() => { act(() => root.unmount()); host.remove(); vi.restoreAllMocks(); vi.unstubAllGlobals() })
function render(reducedMotion = false): void {
  act(() => root.render(<ColliePortraitFrame state="idle" reducedMotion={reducedMotion} fallbackSrc="idle.webp" />))
  act(() => images.forEach(image => image.onload?.()))
}
it('replaces the fallback after a successful canvas draw, leaving one dog', () => {
  render()
  act(() => { const batch = [...frames.values()]; frames.clear(); batch.forEach(cb => cb(16)) })
  expect(draw).toHaveBeenCalled()
  expect(host.querySelector('img')?.hidden ?? true).toBe(true)
})
it('never polls desktop pointer coordinates or turns toward mouse movement', async () => {
  const pointer = vi.fn().mockResolvedValue({ x: 600, y: 150 })
  vi.stubGlobal('collie', { portraitPointer: pointer })
  render()
  const canvas = host.querySelector('canvas')!
  vi.spyOn(canvas, 'getBoundingClientRect').mockReturnValue({ left: 100, top: 100, width: 100, height: 100 } as DOMRect)
  async function tick(now: number): Promise<void> {
    await act(async () => { const batch = [...frames.values()]; frames.clear(); batch.forEach(cb => cb(now)); await Promise.resolve() })
  }
  for (let t = 20; t <= 200; t += 20) await tick(t)
  expect(canvas.dataset.pointerSource).toBeUndefined()
  const mouth = canvas.dataset.mouth
  pointer.mockResolvedValue({ x: -300, y: 150 })
  act(() => window.dispatchEvent(new Event('blur')))
  for (let t = 220; t <= 600; t += 20) await tick(t)
  expect(canvas.dataset.mouth).toBe(mouth)
  expect(pointer).not.toHaveBeenCalled()
  Object.defineProperty(document, 'hidden', { configurable: true, value: true })
  act(() => document.dispatchEvent(new Event('visibilitychange')))
  const count = pointer.mock.calls.length
  await tick(1000)
  expect(pointer).toHaveBeenCalledTimes(count)
  expect(frames.size).toBe(0)
})

it('retains the existing textures and starts a new expression from the current pose', () => {
  render()
  const count = images.length
  act(() => root.render(<ColliePortraitFrame state="completion" reducedMotion={false} fallbackSrc="idle.webp" />))
  act(() => { const batch = [...frames.values()]; frames.clear(); batch.forEach(cb => cb(16)) })
  const canvas = host.querySelector('canvas')!
  expect(Number(canvas.dataset.mouth)).toBeGreaterThan(.65)
  expect(Number(canvas.dataset.mouth)).toBeLessThan(.8)
  act(() => root.render(<ColliePortraitFrame state="error" reducedMotion={false} fallbackSrc="idle.webp" />))
  expect(images).toHaveLength(count)
  expect(frames.size).toBe(1)
  expect(host.querySelector('img')!.hidden).toBe(true)
})

it('updates reduced-motion expressions without leaving a stale neutral face', () => {
  render(true)
  act(() => root.render(<ColliePortraitFrame state="sleepy" reducedMotion fallbackSrc="idle.webp" />))
  expect(host.querySelector('canvas')!.dataset.lids).toBe('1.000')
  expect(frames.size).toBe(0)
})
it('stops JavaScript animation while the document is hidden and resumes one loop', () => {
  render()
  Object.defineProperty(document, 'hidden', { configurable: true, value: true })
  act(() => document.dispatchEvent(new Event('visibilitychange')))
  expect(frames.size).toBe(0)
  Object.defineProperty(document, 'hidden', { configurable: true, value: false })
  act(() => document.dispatchEvent(new Event('visibilitychange')))
  expect(frames.size).toBe(1)
})
it('draws a single reduced-motion frame without scheduling animation', () => {
  render(true)
  expect(draw).toHaveBeenCalled()
  expect(frames.size).toBe(0)
})
it('keeps the fallback visible when a preference restart waits for images', () => {
  render()
  act(() => { const batch = [...frames.values()]; frames.clear(); batch.forEach(cb => cb(16)) })
  expect(host.querySelector('img')!.hidden).toBe(true)
  const loadedCount = images.length
  act(() => root.render(<ColliePortraitFrame state="idle" reducedMotion fallbackSrc="idle.webp" />))
  expect(host.querySelector('img')!.hidden).toBe(false)
  expect(host.querySelector('canvas')!.hidden).toBe(true)
  expect(frames.size).toBe(0)
  act(() => images.slice(loadedCount).forEach(image => image.onload?.()))
  expect(host.querySelector('img')!.hidden).toBe(true)
  expect(host.querySelector('canvas')!.hidden).toBe(false)
  expect(frames.size).toBe(0)
})
it('shows the fallback on context loss and restores a single canvas on recovery', () => {
  render()
  const canvas = host.querySelector('canvas')!
  act(() => canvas.dispatchEvent(new Event('contextlost', { cancelable: true })))
  expect(host.querySelector('img')!.hidden).toBe(false)
  expect(canvas.hidden).toBe(true)
  expect(frames.size).toBe(0)
  act(() => canvas.dispatchEvent(new Event('contextrestored')))
  expect(frames.size).toBe(1)
  act(() => { const batch = [...frames.values()]; frames.clear(); batch.forEach(cb => cb(16)) })
  expect(host.querySelector('img')!.hidden).toBe(true)
  expect(canvas.hidden).toBe(false)
})
it('keeps the fallback when the texture fails to load', () => {
  act(() => root.render(<ColliePortraitFrame state="idle" reducedMotion={false} fallbackSrc="missing.webp" />))
  act(() => (images[0] as unknown as { onerror: () => void }).onerror())
  expect(host.querySelector('img')!.hidden).toBe(false)
  expect(host.querySelector('canvas')!.hidden).toBe(true)
  expect(frames.size).toBe(0)
})

it('advances the clock without repainting identical pixels and redraws on resize or restoration', () => {
  render()
  const canvas = host.querySelector('canvas')!
  const bounds = vi.spyOn(canvas, 'getBoundingClientRect')
  const tick = (time: number): void => {
    const batch = [...frames.values()]
    frames.clear()
    batch.forEach(cb => cb(time))
  }
  tick(20)
  const clock = canvas.dataset.clock
  draw.mockClear()
  tick(40)
  expect(canvas.dataset.clock).not.toBe(clock)
  expect(draw).not.toHaveBeenCalled()
  bounds.mockReturnValue({ width: 200 } as DOMRect)
  tick(60)
  expect(draw).toHaveBeenCalled()
  draw.mockClear()
  canvas.dispatchEvent(new Event('contextlost'))
  canvas.dispatchEvent(new Event('contextrestored'))
  tick(80)
  expect(draw).toHaveBeenCalled()
})
