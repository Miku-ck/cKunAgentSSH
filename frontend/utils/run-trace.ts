/**
 * 运行视图的轨迹派生层（spec 2026-09-29-home-command-panel · 接缝 S1a）
 *
 * 输入是某条 run 的扁平工具调用流水（DB 回放），输出「步」（按 iteration 归批）
 * 与「事件流」（到达序）两份视图，AgentFullTrace 读它渲染。两个视角必须同源：
 * 分组口径各写一遍，就会出现「第 3 步和第 3 张卡指向不同调用」这种错位。
 *
 * 与 store 的接口是**结构型**的（TraceInputEntry 只声明本模块读的那几个字段），
 * 所以不需要把 agent.ts 的私有 ToolCallEntry 导出来，也不会逼着固化快照
 * （AgentTraceSnapshot）跟着长出这些字段 —— 快照那条路只服务聊天气泡，没有
 * 时长字段可读。
 *
 * 第四条口径：循环每轮索引恰好 +1，所以观测到的最大编号以下的任何空洞都是
 * 真实存在过的「仅思考、未调工具」轮 —— 补成 synthetic 占位步，轨迹不再
 * 「第 1 步直接第 3 步」。占位步没有事件、不参与状态与计时。调用方若已知
 * 总轮数（agent_runs.iteration），连**末尾**仅思考的几轮也能补齐。
 */

/** 本模块实际读到的字段；agent store 的 ToolCallEntry 结构上满足它 */
export interface TraceInputEntry {
  id: string
  tool: string
  args?: Record<string, unknown>
  /** undefined = 未回填（在途）；空串是"跑完了、没输出"，两者不同 */
  result?: string
  /** undefined = 结果还没回来时的未知，不等于失败 */
  success?: boolean
  timestamp: number
  iteration?: number
  /** 后端实测耗时；undefined = 没量过，0 = 量到 0（见 R0 的同名口径） */
  durationMs?: number
}

export type TraceStepState = 'done' | 'failed' | 'running'

/** 事件流里的一条 = 原条目（事件本身不属于任何步的渲染分组，步用 eventIndexes 反查） */
export type TraceEventView = TraceInputEntry

export interface TraceStepView {
  /** 批次号 = 后端 agent 循环的 iteration；null = 这批条目没带 iteration。
   *  run-head 的「第 n 步」读它，而不是读 steps.length —— 只思考不调工具的迭代
   *  不产生条目，用数组下标当步号会跳号。 */
  iteration: number | null
  /** 占位步：该轮没有任何工具调用（由循环索引连续性推断），不是真实批次 */
  synthetic: boolean
  state: TraceStepState
  /** 这批占 events 里的哪几格（到达序内的下标） */
  eventIndexes: number[]
  /** 量到的耗时之和；一条都没量到时是 undefined —— 不是 0 */
  durationMs?: number
  /** 时长求和的分母：这批有几条真被量过。小于 eventIndexes.length
   *  即"部分计时"，视图据此标灰，而不是拿一个偏小的总数当全批耗时。 */
  measuredCount: number
}

export interface TraceModel {
  events: TraceEventView[]
  steps: TraceStepView[]
  /** 最新一个在途批次的下标；没有在途批次时 -1。run 收尾后应回落到 -1，
   *  否则定格视图里最后一行还在闪"进行中"。 */
  activeStepIndex: number
}

const NO_ITERATION = '__no_iteration__'

/**
 * @param totalRounds 该 run 的已执行轮数（agent_runs.iteration）；给出时末尾
 *   「仅思考」轮也补到它为止，步数上限与运行头部「迭代 X/max」一致。
 */
export function buildTraceModel(entries: readonly TraceInputEntry[], totalRounds?: number): TraceModel {
  const events: TraceEventView[] = []
  // 按首次出现归批：后端重发同一 iteration 时并进原批，而 events 不因归批重排
  const buckets = new Map<number | typeof NO_ITERATION, number[]>()

  entries.forEach((entry, index) => {
    const key = entry.iteration ?? NO_ITERATION
    const bucket = buckets.get(key)
    if (bucket) bucket.push(index)
    else buckets.set(key, [index])
    events.push({ ...entry })
  })

  const realStep = (iteration: number | null, indexes: number[]): TraceStepView => {
    let state: TraceStepState = 'done'
    let durationMs: number | undefined
    let measuredCount = 0
    for (const i of indexes) {
      const e = events[i]
      // 顺序：未回填 > 失败 > 完成。一条没回来的批谈不上成败。
      if (e.result === undefined) state = 'running'
      else if (e.success === false && state !== 'running') state = 'failed'
      if (typeof e.durationMs === 'number') {
        durationMs = (durationMs ?? 0) + e.durationMs
        measuredCount++
      }
    }
    return { iteration, synthetic: false, state, eventIndexes: indexes, durationMs, measuredCount }
  }

  // 编号轮按 iteration 升序（到达序只保证 events，不保证轮次单调）；0..最大编号
  // 之间的空洞补 synthetic 占位步 —— 循环从 0 起每轮 +1，空洞必是「仅思考」轮。
  const steps: TraceStepView[] = []
  const numbered = [...buckets.keys()]
    .filter((k): k is number => k !== NO_ITERATION)
    .sort((a, b) => a - b)
  if (numbered.length || (typeof totalRounds === 'number' && totalRounds > 0)) {
    const observedLast = numbered.length ? numbered[numbered.length - 1] : -1
    // 观测值优先：DB 里真出现过的编号不被 totalRounds 截短（两口径不一致时以记录为准）
    const knownLast = typeof totalRounds === 'number' && totalRounds > 0 ? totalRounds - 1 : -1
    const last = Math.max(observedLast, knownLast)
    for (let it = 0; it <= last; it++) {
      const idxs = buckets.get(it)
      steps.push(idxs
        ? realStep(it, idxs)
        : { iteration: it, synthetic: true, state: 'done', eventIndexes: [], durationMs: undefined, measuredCount: 0 })
    }
  }
  const tail = buckets.get(NO_ITERATION)
  if (tail) steps.push(realStep(null, tail))

  let activeStepIndex = -1
  steps.forEach((s, i) => { if (s.state === 'running') activeStepIndex = i })

  return { events, steps, activeStepIndex }
}
