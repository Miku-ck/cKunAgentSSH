/**
 * 后台持续执行回显轮询（#1）。
 *
 * GoalContinuationEngine 的 headless run 没有 SSE 流，结果只落库；当前会话的
 * 已批准计划仍有未完成步骤且自动推进未暂停时，本 composable 定时让 store 拉取
 * 后端最新消息并回显到任务台（累计变化时刷新计划快照，任务台不可见时点未读）。
 * 条件判定是纯函数 `isBackgroundEchoActive`，本文件只管生命周期与节流。
 */
import { onMounted, onUnmounted } from 'vue'
import { useAgentStore } from '@/stores/agent'
import { useGoalPlanStore } from '@/stores/goal-plan'
import { useSshAiStore } from '@/stores/ssh-ai'
import { isBackgroundEchoActive } from '@/utils/background-echo'

/** 4s：后台 run 只在起止各落一条消息，兼顾及时性与轮询开销 */
export const BACKGROUND_ECHO_POLL_MS = 4000

export function useBackgroundEcho(): void {
  const agentStore = useAgentStore()
  const goalPlan = useGoalPlanStore()
  const sshAi = useSshAiStore()
  let timer: ReturnType<typeof setInterval> | null = null
  let inFlight = false

  async function tick(): Promise<void> {
    if (inFlight || agentStore.isRunning) return
    if (typeof document !== 'undefined' && document.hidden) return
    const cid = goalPlan.conversationId
    if (!cid || !isBackgroundEchoActive(goalPlan.snapshot)) return
    const beforeAssist = sshAi.messages.filter((m) => m.role === 'assistant').length
    inFlight = true
    try {
      const changed = await sshAi.syncBackgroundMessages(cid)
      if (!changed) return
      // 新消息落地多半伴随步骤推进：同步刷新计划快照；任务台不可见时点亮未读
      void goalPlan.loadSnapshot(cid)
      const afterAssist = sshAi.messages.filter((m) => m.role === 'assistant').length
      if (afterAssist > beforeAssist && !sshAi.homeVisible) sshAi.unreadReply = true
    } finally {
      inFlight = false
    }
  }

  onMounted(() => {
    timer = setInterval(() => { void tick() }, BACKGROUND_ECHO_POLL_MS)
    void tick()
  })
  onUnmounted(() => {
    if (timer !== null) clearInterval(timer)
    timer = null
  })
}
