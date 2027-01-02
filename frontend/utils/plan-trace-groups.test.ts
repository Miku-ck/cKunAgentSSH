import { describe, expect, it } from 'vitest'
import { groupToolCallsByStep, recentStepToolSummaries, type TraceToolLike } from './plan-trace-groups'

function tc(overrides: Partial<TraceToolLike>): TraceToolLike {
  return { id: 't1', tool: 'shell_exec', ...overrides }
}

describe('groupToolCallsByStep', () => {
  it('按 stepNo 升序分组，忽略 0 / undefined / 负数 / 非整数', () => {
    const input = [
      tc({ id: 'a', stepNo: 3 }),
      tc({ id: 'b', stepNo: 0 }),
      tc({ id: 'c' }),
      tc({ id: 'd', stepNo: -1 }),
      tc({ id: 'e', stepNo: 1.5 }),
      tc({ id: 'f', stepNo: 1 }),
      tc({ id: 'g', stepNo: 3 }),
    ]
    const groups = groupToolCallsByStep(input)
    expect(groups.map(g => g.stepNo)).toEqual([1, 3])
    expect(groups[1]!.tools.map(t => t.id)).toEqual(['a', 'g'])
    expect(input.map(t => t.id)).toEqual(['a', 'b', 'c', 'd', 'e', 'f', 'g'])
  })

  it('统计 running / succeeded / failed', () => {
    const groups = groupToolCallsByStep([
      tc({ id: '1', stepNo: 2 }),
      tc({ id: '2', stepNo: 2, result: 'ok', success: true }),
      tc({ id: '3', stepNo: 2, result: 'err', success: false }),
      tc({ id: '4', stepNo: 2, result: '', success: undefined }),
    ])
    expect(groups[0]).toMatchObject({ stepNo: 2, running: 1, succeeded: 2, failed: 1 })
  })

  it('空列表返回空数组', () => {
    expect(groupToolCallsByStep([])).toEqual([])
  })
})

describe('recentStepToolSummaries', () => {
  it('只取该步有可读参数的最近 limit 条（最新在前），不输出内部工具名', () => {
    const calls = [
      tc({ id: '1', stepNo: 1, args: { command: 'df -h' } }),
      tc({ id: '2', stepNo: 2, args: { command: '别步骤的命令' } }),
      tc({ id: '3', stepNo: 1, tool: 'read_file', args: { path: '/etc/nginx/nginx.conf' } }),
      tc({ id: '4', stepNo: 1, tool: 'internal_tool', args: { unknown_key: 1 } }),
      tc({ id: '5', stepNo: 1, args: { cmd: 'systemctl status nginx\n第二行' } }),
    ]
    const out = recentStepToolSummaries(calls, 1, 2)
    expect(out).toEqual(['systemctl status nginx', '/etc/nginx/nginx.conf'])
    expect(out.join('\n')).not.toContain('internal_tool')
  })

  it('无匹配组或无参数摘要时返回空数组', () => {
    expect(recentStepToolSummaries([tc({ stepNo: 1, args: {} })], 9)).toEqual([])
  })
})
