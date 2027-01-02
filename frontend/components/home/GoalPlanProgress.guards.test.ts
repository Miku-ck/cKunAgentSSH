/**
 * GoalPlanProgress / PlanTaskCard 挂载边界守卫（?raw 静态契约，仓库先例模式 —— 无组件测试环境）。
 *
 * 钉住三件事：
 * 1. 面板整卡 v-if="gp.hasContent"：无 goal 无 plan 时不渲染（挂载边界）；
 * 2. 面板挂在 HomeWorkspace 的 composer-wrap、ApprovalDock 与 HomeComposer 之间
 *    （不进 home-messages 消息流 —— 结构化状态不属于消息）；
 * 3. Plan 门控在 PlanTaskCard：仅「确认并执行」不弹二次确认直接前台执行，「放弃」必须确认；
 *    工具过程摘要只按 step_no 展示可读命令，不暴露内部工具名。
 */
import { describe, expect, it } from 'vitest'
import rawPanel from './GoalPlanProgress.vue?raw'
import rawCard from './PlanTaskCard.vue?raw'
import rawDraftBar from './PlanDraftBar.vue?raw'
import rawWorkspace from '@/components/home/HomeWorkspace.vue?raw'

const panel = rawPanel.replace(/\r\n/g, '\n')
const card = rawCard.replace(/\r\n/g, '\n')
const draftBar = rawDraftBar.replace(/\r\n/g, '\n')
const workspace = rawWorkspace.replace(/\r\n/g, '\n')

describe('GoalPlanProgress 挂载边界', () => {
  it('整卡 v-if="gp.hasContent"：无内容不渲染，Plan 子卡挂载于面板内', () => {
    expect(panel).toContain('v-if="gp.hasContent"')
    expect(panel).toContain('data-testid="goal-plan-progress"')
    expect(panel).toContain('<PlanTaskCard />')
  })

  it('面板与计划草稿条位于 composer-wrap 内、HomeComposer 前、不进 home-messages', () => {
    const wrapStart = workspace.indexOf('class="composer-wrap"')
    const panelAt = workspace.indexOf('<GoalPlanProgress')
    const draftAt = workspace.indexOf('<PlanDraftBar')
    const composerAt = workspace.indexOf('<HomeComposer')
    const messagesAt = workspace.indexOf('class="home-messages"')
    expect(panelAt).toBeGreaterThan(wrapStart)
    expect(panelAt).toBeGreaterThan(messagesAt)
    expect(panelAt).toBeLessThan(composerAt)
    expect(draftAt).toBeGreaterThan(panelAt)
    expect(draftAt).toBeLessThan(composerAt)
  })

  it('计划草稿条门控在 intentPending.plan，不拼 prompt 句子', () => {
    expect(draftBar).toContain('v-if="sshAi.intentPending.plan"')
    expect(draftBar).toContain('v-model="sshAi.planDraftText"')
    expect(draftBar).not.toContain('INTENT_SENTENCES')
  })

  it('旧聚焦路径已退役：无 focusSection/GoalCreateDialog/toast/自动轮询，工具名红线保留', () => {
    for (const src of [panel, card]) {
      expect(src).not.toContain('focusSection')
      expect(src).not.toContain('GoalCreateDialog')
      expect(src).not.toContain('toast.info')
      expect(src).not.toContain('scrollIntoView')
      expect(src).not.toContain('setInterval')
      expect(src).not.toMatch(/plan_propose|goal_propose|todo_write/)
    }
  })

  it('目标裁决与修订按钮经二次确认，且走乐观锁与 achieved 语义', () => {
    expect(panel).toContain('>确认达成</button>')
    expect(panel).toContain('>修订标准</button>')
    expect(panel).toContain('onConfirmAchieved')
    expect(panel).toContain("adjudication: 'user_confirmed', achieved: true")
    expect(panel).toContain('expected_version: goal.version')
    expect(panel).not.toMatch(/\ballCriteriaMet\s*\(/)
    expect(panel).toContain('v-model="editStatement"')
    expect(panel).toContain("editCriteria.value.split('\\n')")
  })

  it('Plan 待确认：内联草稿编辑与保存草稿走 store，仅确认并执行直接开跑', () => {
    expect(card).toContain('plan.status === \'awaiting_approval\'')
    expect(card).toContain('data-testid="plan-steps-editor"')
    expect(card).toContain('data-testid="plan-confirm-run"')
    expect(card).toContain('data-testid="plan-save-draft"')
    expect(card).toContain('v-for="(d, i) in stepDrafts"')
    expect(card).toContain('moveStep(i, -1)')
    expect(card).toContain('moveStep(i, 1)')
    expect(card).toContain('removeStep(i)')
    expect(card).toContain('gp.savePlanSteps(')
    expect(card).toContain('gp.approvePlan(p.plan_id, cleanDrafts())')
    expect(card).toContain('executePlanId: p.plan_id')
  })

  it('确认并执行函数体内不弹二次确认；全卡唯一 confirm 留给放弃（danger: true）', () => {
    const start = card.indexOf('async function onConfirmAndRun')
    const end = card.indexOf('function onContinue', start)
    expect(start).toBeGreaterThan(0)
    expect(end).toBeGreaterThan(start)
    const confirmRunBody = card.slice(start, end)
    expect(confirmRunBody).not.toContain('confirm(')
    expect(confirmRunBody).toContain('sshAi.sendMessage(')
    expect((card.match(/await confirm\(/g) ?? []).length).toBe(1)
    expect(card).toContain("danger: true")
  })

  it('Plan 执行态：折叠摘要、继续执行 / 停止本轮与步骤工具摘要投影', () => {
    expect(card).toContain('data-testid="plan-summary-row"')
    expect(card).toContain('继续执行（剩 {{ remainingCount }} 步）')
    expect(card).toContain('停止本轮')
    expect(card).toContain('activitySummaries(s)')
    expect(card).toContain('s.evidence')
    expect(card).toContain('s.blocked_reason')
    expect(card).toContain('步骤已调整')
  })
})
