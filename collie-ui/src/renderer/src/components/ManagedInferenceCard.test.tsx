// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, expect, it, vi } from 'vitest'
import ManagedInferenceCard from './ManagedInferenceCard'
let root: Root
let host: HTMLDivElement
const status={configured:true,available:true,signedIn:true,remaining:10,limit:20,resetsAt:null,message:'Included AI'}
async function render(value= status) {
  Object.assign(globalThis,{IS_REACT_ACT_ENVIRONMENT:true})
  const api={inferenceStatus:vi.fn(async()=>value),useInference:vi.fn(async()=>({configured:true}))}
  Object.defineProperty(window,'account',{value:api,configurable:true})
  host=document.createElement('div')
  document.body.append(host)
  root=createRoot(host)
  const activated=vi.fn()
  await act(async()=>{root.render(<ManagedInferenceCard onActivated={activated}/>)})
  return {api,activated}
}
afterEach(async()=>{await act(async()=>root.unmount());host.remove()})
it('does not render a dead card in builds without Collie AI endpoint',async()=>{
  const {api}=await render({...status,configured:false,available:false,signedIn:false})
  expect(host.querySelector('button')).toBeNull()
  expect(api.useInference).not.toHaveBeenCalled()
})
it('shows the included allowance and activates the managed route when signed in',async()=>{
  const {api,activated}=await render()
  expect(host.textContent).toContain('10 of 20 included allowance left')
  await act(async()=>host.querySelector('button')!.click())
  expect(api.useInference).toHaveBeenCalledOnce()
  expect(activated).toHaveBeenCalledOnce()
})
it('cannot activate included AI when account status is unavailable',async()=>{
  const {api}=await render({...status,signedIn:false})
  const button=host.querySelector('button')!
  expect(button.disabled).toBe(true)
  await act(async()=>button.click())
  expect(api.useInference).not.toHaveBeenCalled()
})
it('exhausted allowances cannot activate a fallback',async()=>{
  const {api}=await render({...status,available:false,remaining:0})
  expect(host.querySelector('button')!.disabled).toBe(true)
  expect(api.useInference).not.toHaveBeenCalled()
})

it('clears stale allowance and activation on refresh failure and recovers on retry', async () => {
  const { api } = await render()
  const [activate, refresh] = host.querySelectorAll('button')
  api.inferenceStatus.mockRejectedValueOnce(new Error('offline'))
  await act(async () => refresh.click())
  expect(host.textContent).toContain('Collie AI is unavailable')
  expect(host.textContent).not.toContain('Checking included AI')
  expect(host.textContent).not.toContain('10 of 20')
  expect(activate.disabled).toBe(true)
  await act(async () => activate.click())
  expect(api.useInference).not.toHaveBeenCalled()

  await act(async () => refresh.click())
  expect(host.textContent).not.toContain('unavailable')
  expect(host.textContent).toContain('10 of 20')
  expect(activate.disabled).toBe(false)
})

it('disables refresh and activation while the new allowance is pending', async () => {
  const { api } = await render()
  const [activate, refresh] = host.querySelectorAll('button')
  let finish!: (value: typeof status) => void
  api.inferenceStatus.mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
  await act(async () => refresh.click())
  expect(host.textContent).toContain('Checking included AI')
  expect(host.textContent).not.toContain('10 of 20')
  expect(activate.disabled).toBe(true)
  expect(refresh.disabled).toBe(true)
  await act(async () => finish({ ...status, available: false, remaining: 0 }))
  expect(host.textContent).toContain('0 of 20')
  expect(activate.disabled).toBe(true)
  expect(refresh.disabled).toBe(false)
})
