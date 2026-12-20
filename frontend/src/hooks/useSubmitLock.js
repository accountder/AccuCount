import { useCallback, useRef } from 'react'

/**
 * 同步提交锁：同一个 action 在完成（含表单校验、请求、刷新列表）前只执行一次。
 * 用 ref 而不是 state，确保两次点击发生在同一渲染帧时也能立即拦截。
 */
export default function useSubmitLock(cooldownMs = 0) {
  const locked = useRef(false)
  const blockedUntil = useRef(0)
  return useCallback(async (action) => {
    if (locked.current || Date.now() < blockedUntil.current) return undefined
    locked.current = true
    try {
      return await action()
    } finally {
      locked.current = false
      if (cooldownMs > 0) blockedUntil.current = Date.now() + cooldownMs
    }
  }, [cooldownMs])
}