/**
 * 审批与轨迹的边界守卫
 *
 * 审批 = 运行期的瞬时决策（控制面），只活在输入区上方的 ApprovalDock；
 * 执行过程 = DB 权威记录（记录面），只活在运维轨迹页。
 * 两边各抄一份渲染，就会出现「消息里有过程、轨迹页里也有过程」或
 * 「审批卡跟着历史消息滚走」这类边界塌陷。
 */
import { describe, expect, it } from 'vitest'
import messageItem from '@/components/chat/MessageItem.vue?raw'
import messageContentRenderer from '@/components/chat/MessageContentRenderer.vue?raw'
import homeWorkspace from '@/components/home/HomeWorkspace.vue?raw'
import auditView from '@/views/ssh/AuditView.vue?raw'
import sshView from '@/views/ssh/SshView.vue?raw'
import runsTable from '@/components/ssh/AgentRunsTable.vue?raw'
import fullTrace from '@/components/agent/AgentFullTrace.vue?raw'
import agentRunPanel from '@/components/agent/AgentRunPanel.vue?raw'
import approvalDock from '@/components/agent/ApprovalDock.vue?raw'
import approvalCard from '@/components/agent/ApprovalCard.vue?raw'
import deliveryCard from '@/components/agent/DeliveryCard.vue?raw'
import approvalCardCss from '@/styles/approval-card.css?raw'
import clarifyCard from '@/components/agent/ClarifyingWizard.vue?raw'
import agentStoreSource from '@/stores/agent.ts?raw'
import navSource from '@/composables/useSshNavigation.ts?raw'

/** 取某个类选择器的声明体（这几个选择器在文件里都只定义一次） */
function cssBody(source: string, selector: string): string {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return source.match(new RegExp(`${escaped}\\s*\\{([^}]*)\\}`))?.[1] ?? ''
}

describe('AI 界面不再渲染执行过程', () => {
  it('消息里没有内联过程块，也没有内联审批卡', () => {
    expect(messageItem).not.toContain('AgentTraceInline')
    expect(messageItem).not.toContain('AgentFullTrace')
    expect(messageItem).not.toContain('ApprovalCard')
  })

  it('消息只发出带 run 号的跳转', () => {
    expect(messageItem).toContain("'open-trace': [runId: string]")
    expect(messageItem).toContain("emit('open-trace', traceRunId.value)")
  })

  it('任务台把跳转接到导航，并把审批面挂在输入区上方', () => {
    expect(homeWorkspace).toContain('@open-trace="emit(\'open-trace\', $event)"')
    expect(homeWorkspace).toMatch(/<ApprovalDock\s*\/>/)
  })
})

describe('终端交付确认也在决策面', () => {
  it('待确认交付只挂在输入区上方的 ApprovalDock，不回到消息流末尾', () => {
    expect(approvalDock).toContain('<DeliveryCard')
    expect(agentRunPanel).not.toContain('pendingDeliveries')
    expect(agentRunPanel).not.toContain('delivery-section')
  })

  it('交付卡只有确认/拒绝两条结算路径', () => {
    expect(deliveryCard).toContain('confirmDeliver')
    expect(deliveryCard).toContain('rejectDeliver')
    // 已到终态（失败/超时）的结果卡不能再冒出一对结算按钮
    expect(deliveryCard).toContain("delivery.status === 'pending_confirm'")
  })
})

describe('执行失败的结果卡停在决策面', () => {
  // 结果卡只挂「查看详情」等结论性操作；把失败卡也留在审批区，用户当场能看到
  // 哪一步挂了，而不是去轨迹页翻。postFailed 单独一组，必须显式排除避免重复渲染。
  it('ApprovalDock 收敛 failed/timeout 的交付，且排除 postFailed', () => {
    expect(approvalDock).toContain('resultDeliveries')
    expect(approvalDock).toMatch(/postFailed !== true[\s\S]*status === 'failed'/)
    expect(approvalDock).toContain('v-for="d in resultDeliveries"')
    expect(approvalDock).toContain('resultDeliveries.length')
  })

  it('结果卡提供手动关闭入口，回传失败卡不误给关闭（须保留重发结果）', () => {
    expect(deliveryCard).toContain('v-if="canDismissResult"')
    expect(deliveryCard).toContain('dismissResultDelivery(delivery.tool_id)')
  })

  it('回传失败卡只保留「查看详情」与「重发结果」', () => {
    const block = /v-if="isPostFailed"([\s\S]*?)<\/template>/.exec(deliveryCard)?.[1] ?? ''
    expect(block).toContain('查看详情')
    expect(block).toContain('重发结果')
    expect(block.match(/<button/g)).toHaveLength(2)
    // 终态卡不再出现任何结算路径（确认/拒绝只属于 pending_confirm 分支）
    expect(block).not.toContain('确认执行')
    expect(block).not.toContain('拒绝执行')
  })

  it('结果卡仍限高、正文内滚，详情不把动作栏顶出可视区', () => {
    expect(cssBody(deliveryCard, '.delivery-card')).toMatch(/max-height:\s*min\(38vh,\s*340px\)/)
    expect(cssBody(deliveryCard, '.dc-output')).toMatch(/max-height:\s*200px/)
  })
})

describe('审批卡的动作栏常驻可视区', () => {
  // 复合命令的逐段拆解曾把整卡撑过审批区限高，外层滚动把确认/拒绝裁到第一屏
  // 之外 —— 用户看到的是一张没有按钮的卡，run 就停在 pending_confirm。
  it('卡骨架固定头尾，只有正文滚动', () => {
    const card = cssBody(approvalCardCss, '.ap-card')
    expect(card).toMatch(/display:\s*flex/)
    expect(card).toMatch(/flex-direction:\s*column/)
    expect(cssBody(approvalCardCss, '.ap-body')).toMatch(/overflow-y:\s*auto/)
    expect(cssBody(approvalCardCss, '.ap-body')).toMatch(/min-height:\s*0/)
    expect(cssBody(approvalCardCss, '.ap-head')).toMatch(/flex:\s*none/)
    expect(cssBody(approvalCardCss, '.ap-actions')).toMatch(/flex:\s*none/)
  })

  it('两类卡自身限高，且不低于外层的卡队列限高', () => {
    expect(cssBody(approvalCard, '.ap-perm')).toMatch(/max-height:\s*min\(38vh,\s*340px\)/)
    expect(cssBody(deliveryCard, '.delivery-card')).toMatch(/max-height:\s*min\(38vh,\s*340px\)/)
    // 交付区若再单独压一个比卡更矮的限高，卡底部的动作栏会重新被裁掉
    expect(cssBody(approvalDock, '.ad-deliveries')).not.toMatch(/max-height/)
  })
})

describe('运维轨迹页按 run_id 直达', () => {
  it('SshView 把 openTrace 的焦点交给轨迹页', () => {
    expect(sshView).toContain('@open-trace="openTrace"')
    expect(sshView).toContain(':focus-run-id="auditEntry?.runId"')
    expect(sshView).toContain(':focus-seq="auditEntry?.seq"')
  })

  it('从轨迹 tab 进入时清掉上一次直达的筛选（筛选上提后由页头负责）', () => {
    expect(navSource).toContain("runId: ''")
    expect(auditView).toMatch(/else\s*\{\s*runTrace\.value = ''/)
  })

  it('轨迹页切到运行列表分段，页头预填筛选、表格展开该 run', () => {
    expect(auditView).toContain("segment.value = 'runs'")
    expect(auditView).toContain('runTrace.value = props.focusRunId')
    expect(runsTable).toMatch(/expanded\.value = props\.focusRunId \?\? ''/)
  })

  it('展开行回放工具调用时间线，不再写「明细已隐藏」', () => {
    expect(runsTable).toContain('<AgentFullTrace :run-id="r.id" />')
    expect(fullTrace).not.toContain('工具调用明细已隐藏')
    expect(fullTrace).toContain('process.events')
  })
})

describe('意图澄清并入决策面（不再是弹窗）', () => {
  // 澄清卡曾是 Teleport 居中模态；2026-10-23 起与审批同为输入区上方非模态决策卡。
  // 这组守卫钉住：唯一渲染位在 ApprovalDock、AgentRunPanel 不再挂它、卡本体不是模态。
  it('澄清卡只挂在 ApprovalDock，不再挂在消息流末尾的 AgentRunPanel', () => {
    expect(approvalDock).toContain('ClarifyingWizard')
    expect(approvalDock).toContain('clarificationWizard')
    expect(agentRunPanel).not.toContain('ClarifyingWizard')
  })

  it('澄清卡不是模态弹窗：无 Teleport / 遮罩 / aria-modal / 全局 Esc', () => {
    expect(clarifyCard).not.toContain('Teleport')
    expect(clarifyCard).not.toContain('clarify-overlay')
    expect(clarifyCard).not.toContain('aria-modal')
    expect(clarifyCard).not.toMatch(/Escape/)
    expect(clarifyCard).toContain('ap-card')     // 复用审批卡骨架
  })

  it('澄清卡与审批卡同限高，头/动作常驻、正文内滚', () => {
    expect(cssBody(clarifyCard, '.ap-clarify')).toMatch(/max-height:\s*min\(38vh,\s*340px\)/)
  })

  it('澄清提醒 toast 文案对齐审批句式（回首页在输入框上方作答）', () => {
    expect(agentStoreSource).toContain('AI 需要你澄清意图，回首页在输入框上方作答')
    expect(agentStoreSource).not.toContain('需要对不明确的操作进行确认')
  })
})

/**
 * 澄清待答期间，消息流不许再画"AI 正在输出"。
 *
 * 用户报的现象：意图模糊、用户在确认时 AI 看起来还在输出。后端 driver 的澄清
 * 等待闸已把 run 真正挂住（test_clarification_blocking.py 钉的五件事），前端
 * 这半边的形状是：store 出 awaitingClarification → 任务台透传给消息项 →
 * 渲染器把呼吸点换成等待提示。三处接线各自抄一遍就会漂移，故用源码守卫钉住。
 */
describe('澄清待答期间不画“AI 正在输出”', () => {
  it('store 提供 awaitingClarification，任务台把它透传到消息项', () => {
    expect(agentStoreSource).toContain('awaitingClarification')
    expect(homeWorkspace).toContain('agentStore.awaitingClarification')
    expect(homeWorkspace).toContain(':awaiting-user="agentStore.awaitingClarification"')
  })

  it('live 判定接入等待态（blockedOnUser），消息项透传给渲染器', () => {
    expect(homeWorkspace).toContain('isLiveAgentRun(')
    expect(messageItem).toContain('awaitingUser')
    expect(messageItem).toContain(':awaiting-user="awaitingUser"')
  })

  it('渲染器在等待态换掉呼吸点，改画一句话等待提示', () => {
    expect(messageContentRenderer).toContain('awaitingUser')
    expect(messageContentRenderer).toContain('showAwaitingHint')
    expect(messageContentRenderer).toContain('awaiting-hint')
    // 呼吸点的条件里必须排除等待态 —— 两个动画同时画就是"说着等待、动着输出"
    expect(messageContentRenderer).toMatch(/showThinkingDots[\s\S]*!props\.awaitingUser/)
  })
})
