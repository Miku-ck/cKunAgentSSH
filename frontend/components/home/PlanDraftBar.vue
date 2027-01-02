<template>
  <div v-if="sshAi.intentPending.plan" class="pdb" data-testid="plan-draft-bar">
    <div class="pdb-head">
      <label class="pdb-label" for="plan-draft-textarea">计划草稿（可选，一行一步）</label>
      <span class="pdb-hint">填写后跳过确认直接执行；留空则由 AI 先出计划待确认</span>
    </div>
    <textarea
      id="plan-draft-textarea"
      v-model="sshAi.planDraftText"
      class="pdb-textarea"
      rows="3"
      :disabled="agent.isRunning"
      placeholder="例如：&#10;备份当前配置&#10;下发新配置并校验语法&#10;重启服务并验证状态"
      aria-label="计划草稿步骤，一行一步"
    />
  </div>
</template>

<script setup lang="ts">
import { useAgentStore } from '@/stores/agent'
import { useSshAiStore } from '@/stores/ssh-ai'

const sshAi = useSshAiStore()
const agent = useAgentStore()
</script>

<style scoped>
.pdb {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-6);
  width: 100%;
  margin-bottom: var(--spacing-8);
  padding: var(--spacing-8) var(--spacing-12);
  background: var(--bg-elevated);
  border: 1px solid var(--border-subtle);
  border-radius: var(--radius-lg);
}

.pdb-head {
  display: flex;
  align-items: baseline;
  gap: var(--spacing-8);
  flex-wrap: wrap;
}

.pdb-label {
  color: var(--text-primary);
  font-size: 0.8462rem;
  font-weight: 600;
}

.pdb-hint {
  color: var(--text-tertiary);
  font-size: 0.7692rem;
}

.pdb-textarea {
  width: 100%;
  box-sizing: border-box;
  padding: var(--spacing-6) var(--spacing-8);
  background: var(--bg-input);
  border: 1px solid var(--border-input);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
  font-family: var(--font-sans);
  font-size: 0.8462rem;
  line-height: var(--line-height-normal);
  resize: vertical;
}
</style>
