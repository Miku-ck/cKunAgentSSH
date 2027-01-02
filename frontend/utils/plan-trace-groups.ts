/**
 * 计划执行工具过程按步骤号（step_no）分组 — 纯函数（无 store / 组件依赖）。
 *
 * 后端 driver 在 `tool_call_start` 下发 `step_no`（0 / 缺省 = 未归入计划步骤），
 * agent.ts 经 `tool_call_id` 归一存进 `ToolCallEntry.stepNo` 并固化进快照。
 * 计划卡展开时用它把当前 run 的实时工具调用对齐到对应步骤。
 */

export interface TraceToolLike {
  id: string
  tool: string
  args?: Record<string, unknown>
  stepNo?: number
  success?: boolean
  result?: string
}

export interface StepToolGroup {
  stepNo: number
  tools: TraceToolLike[]
  running: number
  succeeded: number
  failed: number
}

/** 按 stepNo 升序分组；stepNo 非正整数（未分步）的调用不进组。 */
export function groupToolCallsByStep(calls: readonly TraceToolLike[]): StepToolGroup[] {
  const buckets = new Map<number, TraceToolLike[]>()
  for (const call of calls) {
    const n = call.stepNo
    if (typeof n !== 'number' || !Number.isInteger(n) || n <= 0) continue
    const list = buckets.get(n)
    if (list) list.push(call)
    else buckets.set(n, [call])
  }
  return [...buckets.keys()].sort((a, b) => a - b).map(stepNo => {
    const tools = buckets.get(stepNo) ?? []
    let running = 0
    let succeeded = 0
    let failed = 0
    for (const t of tools) {
      if (t.result === undefined) running += 1
      else if (t.success === false) failed += 1
      else succeeded += 1
    }
    return { stepNo, tools, running, succeeded, failed }
  })
}

/** 取某一步（1 基 ordinal）在当前 run 里的实时工具调用可读摘要（最多 limit 条，最新的在前）。
 *  只取命令/路径/查询等可读参数摘要，不展示内部工具名。 */
export function recentStepToolSummaries(
  calls: readonly TraceToolLike[],
  stepNo: number,
  limit = 3,
): string[] {
  const group = groupToolCallsByStep(calls).find(g => g.stepNo === stepNo)
  if (!group) return []
  const out: string[] = []
  for (let i = group.tools.length - 1; i >= 0 && out.length < limit; i--) {
    const a = group.tools[i]?.args ?? {}
    const raw = a.command ?? a.cmd ?? a.path ?? a.file_path ?? a.query ?? ''
    if (typeof raw === 'string' && raw.trim()) {
      out.push(raw.trim().split('\n')[0]!.slice(0, 120))
    }
  }
  return out
}
