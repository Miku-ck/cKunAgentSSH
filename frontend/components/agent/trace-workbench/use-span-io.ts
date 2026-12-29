/**
 * 按需解析外置 blob 的 Span 输入/输出（bundle 懒加载配套）。
 *
 * - 仅当 input/output 为空且带对应 *_blob_hash 时才发起单 Span 请求；
 * - 缓存的普通 Map 不进入 Vue 深层响应式（避免大 messages 数组被深度代理拖慢）；
 * - 合入结果时只覆盖 input/output，span 的 status/duration/meta/ctx_delta 始终以最新 bundle 为准。
 */
import { computed, ref, watch, type ComputedRef, type Ref } from 'vue'
import { traceApi, type TraceSpan } from '@/api/trace'
import { logWarn } from '@/utils/logger'

export function spanNeedsIoFetch(s: TraceSpan | null | undefined): boolean {
  if (!s) return false
  const missIn = (s.input === null || s.input === undefined) && Boolean(s.input_blob_hash)
  const missOut = (s.output === null || s.output === undefined) && Boolean(s.output_blob_hash)
  return missIn || missOut
}

export function useResolvedSpan(source: Readonly<Ref<TraceSpan | null>>): {
  displaySpan: ComputedRef<TraceSpan | null>
  ioLoading: ComputedRef<boolean>
  /** 手动重试当前 Span 的完整 IO 拉取（清除缓存与节流时间戳后立即重新拉取） */
  reloadIo: () => void
} {
  const ioCache = new Map<string, { input: unknown; output: unknown }>()
  const lastFetch = new Map<string, number>()
  const loadingKeys = ref<Set<string>>(new Set())
  const tick = ref(0)
  const retryNonce = ref(0)
  const seqByKey = new Map<string, number>()

  const keyOf = (s: TraceSpan | null | undefined) => (s ? `${s.trace_id}:${s.span_id}` : '')

  watch(
    [keyOf, () => source.value?.input_blob_hash, () => source.value?.output_blob_hash, () => source.value?.status, retryNonce],
    () => {
      const s = source.value
      const key = keyOf(s)
      if (!s || !key || !spanNeedsIoFetch(s)) return
      const cached = ioCache.get(key)
      const isRunning = s.status === 'running'
      if (cached && !isRunning) return
      const last = lastFetch.get(key) || 0
      if (isRunning && Date.now() - last < 2000) return
      if (loadingKeys.value.has(key) && Date.now() - last < 2000) return

      const reqSeq = (seqByKey.get(key) || 0) + 1
      seqByKey.set(key, reqSeq)
      loadingKeys.value = new Set(loadingKeys.value).add(key)
      traceApi.getSpan(s.trace_id, s.span_id).then((full) => {
        if (seqByKey.get(key) !== reqSeq) return
        ioCache.set(key, { input: full.input, output: full.output })
        lastFetch.set(key, Date.now())
        tick.value++
      }).catch((e: unknown) => {
        logWarn('useResolvedSpan', '按需加载 Span 完整 IO 失败', e)
        lastFetch.set(key, Date.now())
      }).finally(() => {
        const next = new Set(loadingKeys.value)
        next.delete(key)
        loadingKeys.value = next
      })
    },
    { immediate: true },
  )

  const displaySpan = computed<TraceSpan | null>(() => {
    void tick.value
    const s = source.value
    if (!s) return null
    const c = ioCache.get(keyOf(s))
    if (!c) return s
    return {
      ...s,
      input: c.input !== null && c.input !== undefined ? c.input : s.input,
      output: c.output !== null && c.output !== undefined ? c.output : s.output,
    }
  })

  const ioLoading = computed<boolean>(() => {
    void loadingKeys.value
    const key = keyOf(source.value)
    return Boolean(key && loadingKeys.value.has(key))
  })

  function reloadIo(): void {
    const s = source.value
    if (!s) return
    const key = keyOf(s)
    ioCache.delete(key)
    lastFetch.delete(key)
    loadingKeys.value = new Set([...loadingKeys.value].filter(k => k !== key))
    retryNonce.value++
  }

  return { displaySpan, ioLoading, reloadIo }
}
