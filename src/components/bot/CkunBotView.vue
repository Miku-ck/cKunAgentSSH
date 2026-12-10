<template>
  <section class="bot-view">
    <header v-if="!personaEditor" class="bot-header">
      <div class="brand">
        <button
          v-if="tab === 'chat'"
          type="button"
          class="btn sidebar-toggle"
          :aria-expanded="sidebarOpen"
          aria-label="会话列表"
          @click="sidebarOpen = !sidebarOpen"
        >会话</button>
        <h1>cKunBot</h1>
      </div>
      <nav class="bot-tabs" aria-label="cKunBot 功能">
        <button v-for="item in tabs" :key="item.id" :class="{ active: tab === item.id }" @click="tab = item.id">{{ item.label }}</button>
      </nav>
    </header>

    <!-- 编辑人格是整页而不是弹窗：排在分支链首位，编辑时接管 header 以下全部区域。
         品牌标记由这里下发到编辑器顶栏，取消/保存就与 cKunBot 同一行。 -->
    <PersonaEditor
      v-if="personaEditor"
      :persona="editingPersona"
      :models="models.models"
      :options="personaOptions"
      :packs="stickerPacks"
      @close="personaEditor = false"
      @saved="onPersonaSaved"
    >
      <template #brand><div class="brand"><h1>cKunBot</h1></div></template>
    </PersonaEditor>

    <div v-else-if="tab === 'chat'" class="chat-layout" :class="{ 'sidebar-open': sidebarOpen }">
      <div v-if="sidebarOpen" class="sidebar-backdrop" aria-hidden="true" @click="sidebarOpen = false"></div>
      <aside class="chat-sidebar">
        <div class="channel-switch" role="tablist" aria-label="会话渠道">
          <button role="tab" :aria-selected="store.channel === 'local'" :class="{ active: store.channel === 'local' }" @click="store.selectChannel('local')">本地</button>
          <button role="tab" :aria-selected="store.channel === 'qq'" :class="{ active: store.channel === 'qq' }" @click="store.selectChannel('qq')">QQ</button>
          <button role="tab" :aria-selected="store.channel === 'wechat'" :class="{ active: store.channel === 'wechat' }" @click="store.selectChannel('wechat')">微信</button>
        </div>
        <template v-if="store.channel === 'local'">
          <!-- 没有会话时主区空态自带 CTA，这里不重复一枚「新增会话」 -->
          <button v-if="store.activeConversationId" class="btn btn-new new-chat" :disabled="!store.activePersonaId || store.streaming" @click="createChat">新增会话</button>
          <div class="history-label">陪聊记录</div>
          <div class="conversation-list">
            <div v-for="c in store.filteredConversations" :key="c.id" class="conversation" :class="{ active: c.id === store.activeConversationId }">
              <button class="conversation-main" @click="selectLocal(c.id)">
                <span>{{ c.title }}</span><small>{{ formatLocalDateTime(c.updated_at) }}</small>
              </button>
              <button class="icon-button" title="删除会话" aria-label="删除会话" @click="removeConversation(c.id)">×</button>
            </div>
            <!-- 与远端侧栏同口径：加载中、读取失败、真空三态分开说。
                 空容器会让人把「还没读到」误认为「真的没有」。 -->
            <p v-if="store.loading" class="sidebar-empty">正在读取会话…</p>
            <p v-else-if="store.error && !store.filteredConversations.length" class="sidebar-error">{{ store.error }}</p>
            <p v-else-if="!store.filteredConversations.length" class="sidebar-empty">还没有会话</p>
          </div>
        </template>
        <template v-else>
          <div class="history-label">来自 {{ store.remoteChannelLabel }}</div>
          <div class="conversation-list">
            <!-- 群聊/私聊分组：只有一组时不标（标了等于没分），组内仍是最后消息倒序。 -->
            <template v-for="g in remoteGroups" :key="g.label">
              <div v-if="remoteGroups.length > 1" class="conv-group-label">{{ g.label }}</div>
              <div v-for="c in g.items" :key="c.id" class="conversation" :class="{ active: c.id === store.remoteActiveId }">
                <button class="conversation-main conv-single" :title="remoteRowHint(c)" @click="selectRemote(c.id)">
                  <i class="conv-peer-avatar"><PersonaAvatar :avatar="c.display_avatar" /></i>
                  <span class="conv-title-text">{{ c.display_name || c.title }}</span>
                </button>
                <button
                  type="button"
                  class="icon-button conv-menu"
                  title="自定义显示"
                  aria-label="自定义该会话的显示名与头像"
                  @click="openDisplay(c)"
                >⋯</button>
                <button class="icon-button" title="删除会话" aria-label="删除会话" @click="removeRemote(c.id)">×</button>
              </div>
            </template>
            <!-- 与本地侧栏同口径：切渠道时列表先清空，拉回之前要占位，
                 否则会闪一句「还没有 QQ 消息」把「还没读到」说成「真的没有」。 -->
            <p v-if="store.remoteError" class="sidebar-error">{{ store.remoteError }}</p>
            <p v-else-if="store.remoteConversationsLoading" class="sidebar-empty">正在读取{{ store.remoteChannelLabel }}会话…</p>
            <p v-else-if="!store.remoteConversations.length" class="sidebar-empty">还没有{{ store.remoteChannelLabel }}消息</p>
          </div>
        </template>
      </aside>

      <div class="chat-main">
        <div v-if="!store.isRemote && store.activeConversation" class="chat-titlebar">
          <span class="persona-avatar"><PersonaAvatar :avatar="store.activePersona?.avatar" /></span>
          <div><strong>{{ store.activePersona?.name || 'cKunBot' }}</strong><small>只聊此刻 </small></div>
          <span v-if="store.activeRelation" class="relation-chip" :title="relationHint(store.activeRelation)">
            {{ store.activeRelation.stage }}
            <i class="relation-bar" aria-hidden="true"><b :style="{ width: relationPercent(store.activeRelation) }"></b></i>
          </span>
        </div>
        <div v-else-if="store.isRemote && store.remoteActiveConversation" class="chat-titlebar">
          <span class="persona-avatar"><PersonaAvatar :avatar="remoteActivePersona?.avatar" /></span>
          <div><strong>{{ remotePersonaName }}</strong><small>来自 {{ store.remoteChannelLabel }} · {{ store.remoteActiveConversation.display_name || peerLabel(store.remoteActiveConversation.external_id) }} · 只读</small></div>
          <span v-if="remoteActiveRelation" class="relation-chip" :title="relationHint(remoteActiveRelation)">
            {{ remoteActiveRelation.stage }}
            <i class="relation-bar" aria-hidden="true"><b :style="{ width: relationPercent(remoteActiveRelation) }"></b></i>
          </span>
        </div>
        <div ref="messageListRef" class="bot-messages">
          <div v-if="!store.isRemote && !store.activeConversationId" class="chat-empty">
            <template v-if="store.loading">
              <h2>正在读取…</h2>
            </template>
            <template v-else>
              <h2>今天想聊点什么？</h2>
              <button v-if="!store.activePersonaId" class="btn btn-primary" @click="tab = 'personas'">选择人格</button>
              <button v-else class="btn btn-new" :disabled="store.streaming" @click="createChat">新增会话</button>
            </template>
          </div>
          <!-- 主区不重复侧栏的空态文案：这里只在读取失败时把错误说出来。 -->
          <div v-else-if="store.isRemote && !store.remoteActiveId" class="chat-empty">
            <template v-if="store.remoteConversationsLoading">
              <h2>正在读取…</h2>
            </template>
            <template v-else>
              <h2>{{ store.remoteError ? `${store.remoteChannelLabel} 记录读取失败` : `还没有 ${store.remoteChannelLabel} 消息` }}</h2>
              <p v-if="store.remoteError">{{ store.remoteError }}</p>
            </template>
          </div>
          <!-- 本地与 QQ 记录共用这一份气泡：方向、配色、meta、渲染口径都只按角色决定，
               渠道不再各留一套覆盖，切 tab 就是同一副观感。 -->
          <template v-else>
            <!-- 切会话时 messages 已清空，若直接落进下面的 greeting 分支，
                 用户会看到一句问候闪现再被聊天记录顶掉。messagesLoading 在途时先占位。 -->
            <div v-if="!store.isRemote && store.messagesLoading" class="greeting loading-greeting">
              <span class="loading-dot" aria-hidden="true"></span>
              正在读取聊天记录…
            </div>
            <div v-else-if="!store.isRemote && !store.messages.length && !store.streaming" class="greeting">
              {{ store.activePersona?.greeting || `你好，我是${store.activePersona?.name || 'cKunBot'}。` }}
            </div>
            <!-- 远端切会话时 remoteMessages 已清空，若直接落进下面的空态，
                 用户会看到「这段会话还没有消息」闪现再被记录顶掉。 -->
            <p v-else-if="store.isRemote && store.remoteMessagesLoading" class="qq-empty loading-greeting">
              <span class="loading-dot" aria-hidden="true"></span>
              正在读取{{ store.remoteChannelLabel }}记录…
            </p>
            <p v-else-if="store.isRemote && !store.remoteMessages.length" class="qq-empty">这段会话还没有消息。</p>
            <template v-for="d in messageList" :key="`${d.item.id}-${d.item.bubbleIndex}`">
              <div v-if="d.divider" class="day-divider" role="separator">{{ d.divider }}</div>
              <!-- P4 在场感：还没到投递点的气泡先不渲染（isHiddenBubble），位置由 typing 行占住 -->
              <div v-if="!isHiddenBubble(d.item)" class="bot-message" :class="[d.item.role, { cont: d.cont, 'turn-start': d.item.bubbleIndex === 0 }]">
                <span class="msg-avatar" aria-hidden="true"><PersonaAvatar :avatar="bubbleAvatar(d.item)" /></span>
                <div class="msg-body">
                  <!-- 说话人按「轮」标一次：一轮连发多条只在第一条标，同一人另起一轮也要标 -->
                  <span v-if="d.item.bubbleIndex === 0" class="msg-meta">{{ speakerLabel(d.item) }} · {{ formatLocalDateTime(d.item.created_at) }}</span>
                  <div class="message-content" :class="{ 'sticker-only': d.item.role !== 'user' && !!stickerKey(d.item.bubble) }">
                    <span class="sr-only">{{ speakerLabel(d.item) }}：</span>
                    <div v-if="d.item.images?.length && !d.item.bubbleIndex" class="msg-images">
                      <img
                        v-for="(u, i) in d.item.images"
                        v-show="!imageFailed.has(`${d.item.id}:${i}`)"
                        :key="i"
                        :src="u"
                        class="msg-image"
                        alt="图片"
                        @click="openLightbox(u)"
                        @error="imageFailed.add(`${d.item.id}:${i}`)"
                      />
                    </div>
                    <details v-if="!d.item.bubbleIndex && d.item.role !== 'user' && thinkingOn && d.item.reasoning" class="reasoning"><summary>思考过程</summary><div class="reasoning-body">{{ d.item.reasoning }}</div></details>
                    <img
                      v-if="d.item.role !== 'user' && stickerKey(d.item.bubble) && !stickerFailed.has(`${d.item.id}:${d.item.bubbleIndex}`)"
                      class="msg-sticker"
                      :src="stickerSrc(d.item.bubble)"
                      alt="表情包"
                      @click="openLightbox(stickerSrc(d.item.bubble))"
                      @error="stickerFailed.add(`${d.item.id}:${d.item.bubbleIndex}`)"
                    />
                    <MarkdownStream v-else-if="d.item.role !== 'user' && !stickerFailed.has(`${d.item.id}:${d.item.bubbleIndex}`)" :content="d.item.bubble" />
                    <!-- 图片加载失败时回落到原始标记文本：破图图标比「[表情:开心]」更难读 -->
                    <template v-else-if="d.item.role !== 'user'">{{ d.item.bubble }}</template>
                    <template v-else>{{ d.item.bubble }}</template>
                  </div>
                </div>
              </div>
            </template>
            <template v-if="store.streaming">
              <div v-for="(b, i) in streamBubbles" :key="`stream-${i}`" class="bot-message assistant" :class="{ cont: i > 0, 'turn-start': i === 0 }">
                <span class="msg-avatar" aria-hidden="true"><PersonaAvatar :avatar="bubbleAvatar({ role: 'assistant' })" /></span>
                <div class="msg-body">
                  <div class="message-content">
                    <details v-if="!i && store.streamReasoning && thinkingOn" class="reasoning" open><summary>思考中…</summary><div class="reasoning-body">{{ store.streamReasoning }}</div></details>
                    <MarkdownStream v-if="b" :content="b" />
                    <span v-else class="typing-dots" :class="{ eager: store.pacing === 'eager' }" role="img" aria-label="正在输入"><i></i><i></i><i></i></span>
                  </div>
                </div>
              </div>
            </template>
            <!-- P4 在场感：排程期间的下一条气泡以「正在输入」占位（欲言又止 = 它消失一下再回来） -->
            <template v-else-if="stagingTyping">
              <div class="bot-message assistant">
                <span class="msg-avatar" aria-hidden="true"><PersonaAvatar :avatar="bubbleAvatar({ role: 'assistant' })" /></span>
                <div class="msg-body">
                  <div class="message-content">
                    <span class="typing-dots" role="img" aria-label="正在输入"><i></i><i></i><i></i></span>
                  </div>
                </div>
              </div>
            </template>
          </template>
        </div>
        <div v-if="!store.isRemote && store.error" class="chat-error">
          <span>{{ store.error }}</span>
          <!-- lastFailedText 有值 = 发送失败，重试重发那一句；否则是加载失败，重试重新拉取 -->
          <button class="btn btn-sm" @click="store.lastFailedText ? retry() : store.init()">{{ store.lastFailedText ? '重试' : '重新加载' }}</button>
        </div>
        <div v-if="store.isRemote && store.remoteActiveId" class="readonly-bar">
          <span>来自 {{ store.remoteChannelLabel }} · 仅供查看，回复请在{{ store.remoteChannelLabel }}里进行</span>
          <!-- 只读侧唯一的出口：不等阈值与窗口，真往这个会话发一句并把结果念回来。
               微信没有主动发送通道（后端会直接拒），所以这个按钮只在 QQ 上挂。 -->
          <button
            v-if="store.channel === 'qq'"
            type="button"
            class="btn btn-sm"
            title="不等频率窗口，直接往这个会话发一句主动消息（照常占 12 小时间隔与当日配额）"
            :disabled="store.probing"
            @click="probeOnce"
          >{{ store.probing ? '发送中…' : '试一句' }}</button>
          <span v-if="store.probeNote" class="probe-note">{{ store.probeNote }}</span>
        </div>
        <form v-if="!store.isRemote && store.activeConversationId" class="chat-composer" @submit.prevent="send">
          <textarea
            ref="composerRef"
            v-model="draft"
            class="composer-input"
            :class="{ 'with-count': nearLimit }"
            rows="1"
            maxlength="20000"
            placeholder="说点什么…"
            aria-label="聊天内容"
            @input="growComposer"
            @keydown="onComposerKeydown"
          />
          <span v-if="nearLimit" class="composer-count" :class="{ full: draft.length >= MAX_DRAFT }">{{ draft.length }} / {{ MAX_DRAFT }}</span>
          <button
            v-if="store.streaming"
            type="button"
            class="composer-send stop"
            title="停止生成"
            aria-label="停止生成"
            @click="store.stopGenerating()"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><rect x="7" y="7" width="10" height="10" rx="1" fill="currentColor" stroke="none"/></svg>
          </button>
          <button v-else type="submit" class="composer-send" title="发送" aria-label="发送" :disabled="!draft.trim()">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><line x1="12" y1="19" x2="12" y2="5"/><polyline points="5 12 12 5 19 12"/></svg>
          </button>
        </form>
      </div>
    </div>

    <div v-else-if="tab === 'personas'" class="persona-page">
      <div class="section-heading"><h3>人格</h3><button v-if="store.personas.length" class="btn btn-new" @click="openPersona()">新增人格</button></div>
      <!-- 空状态独立成 flex:1 的居中容器：与列表拆成两个同级空壳，否则平分高度把居中顶偏。
           加载中、加载失败、真空三态分开说：网络慢时不能说「还没有人格」，用户会当真。 -->
      <div v-if="!store.personas.length" class="persona-empty">
        <p v-if="store.loading">正在读取人格…</p>
        <p v-else-if="store.error">{{ store.error }}</p>
        <template v-else>
          <p>还没有人格</p>
          <button class="btn btn-new" @click="openPersona()">新增人格</button>
        </template>
      </div>
      <div v-else class="persona-grid">
        <article v-for="p in store.personas" :key="p.id" class="persona-card">
          <div class="persona-card-head">
            <span class="persona-large-avatar"><PersonaAvatar :avatar="p.avatar" /></span>
            <div>
              <h3>{{ p.name }}<span v-if="p.is_builtin" class="default-chip">默认</span></h3>
              <span>{{ modelName(p.model_id) }}</span>
            </div>
            <span v-if="store.relations[p.id]" class="relation-chip small" :title="relationHint(store.relations[p.id])">{{ store.relations[p.id].stage }}</span>
          </div>
          <p class="personality">{{ p.personality || '还没有写下性格描述。' }}</p>
          <p class="persona-greeting">“{{ p.greeting }}”</p>
          <div class="persona-actions">
            <button class="btn btn-sm btn-primary" @click="chatWith(p.id)">聊天</button>
            <button class="btn btn-sm" @click="openPersona(p)">编辑</button>
            <button class="btn btn-sm" @click="copyPersona(p.id)">复制</button>
            <button v-if="!p.is_builtin" class="btn btn-sm btn-danger" @click="removePersona(p)">删除</button>
          </div>
        </article>
      </div>
    </div>

    <ConnectionPage v-else :personas="store.personas" />

    <!-- 远端（QQ / 微信）会话显示覆盖：只改本地看到的名字/头像，真实群资料不采集不改写。
         弹窗绑点进来的那一行，不是当前活动会话。 -->
    <BaseModal v-if="displayTarget" title="自定义显示" @close="displayTarget = null">
      <AvatarPicker v-model="displayAvatar" :clearable="false">
        <template #fields>
          <label class="display-field">
            <span>会话显示名</span>
            <input v-model.trim="displayName" maxlength="50" :placeholder="displayTarget.title" />
          </label>
        </template>
      </AvatarPicker>
      <p v-if="displayError" class="form-error">{{ displayError }}</p>
      <template #actions>
        <button type="button" class="btn btn-ghost display-reset" @click="resetDisplay">恢复默认</button>
        <button type="button" class="btn" @click="displayTarget = null">取消</button>
        <button type="button" class="btn btn-primary" :disabled="displaySaving" @click="saveDisplay">{{ displaySaving ? '保存中…' : '保存' }}</button>
      </template>
    </BaseModal>

    <ChatImageLightbox :visible="!!lightboxUrl" :src="lightboxUrl" @close="lightboxUrl = ''" />
  </section>
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import PersonaAvatar from './PersonaAvatar.vue'
import PersonaEditor from './PersonaEditor.vue'
import ConnectionPage from './ConnectionPage.vue'
import BaseModal from '@/components/common/BaseModal.vue'
import { formatLocalDateTime } from '@/utils/datetime'
import { bubbleDeliveryPlan, decorateMessages, expandBubbles, peerLabel, personaName, splitBubbles } from '@/utils/bot-chat-decor'
import { stickerAssetUrl, stickerKey, stripStickerTokens } from '@/utils/bot-stickers'
import { shouldFollowScroll } from '@/utils/scroll-follow'
import AvatarPicker from './AvatarPicker.vue'
import ChatImageLightbox from './ChatImageLightbox.vue'
import { botApi, type BotConversation, type BotPersona, type BotPersonaOptions, type BotStickerPack } from '@/api/bot'
import { toFriendlyMessage } from '@/api/base'
import { useBotStore } from '@/stores/bot'
import { useModelsStore } from '@/stores/models'
import { useToastStore } from '@/stores/toast'
import { useConfirm } from '@/composables/useConfirm'

const tabs = [{ id: 'chat', label: '陪聊' }, { id: 'personas', label: '人格' }, { id: 'connection', label: '连接' }] as const
// Markdown 渲染栈体积大：异步引入，不进首屏包（与主聊天页同口径）。
const MarkdownStream = defineAsyncComponent(() => import('@/components/chat/MarkdownStream.vue'))
const tab = ref<(typeof tabs)[number]['id']>('chat')
const store = useBotStore()
const models = useModelsStore()
const toast = useToastStore()
const { confirm } = useConfirm()
const draft = ref('')
const messageListRef = ref<HTMLElement | null>(null)
const composerRef = ref<HTMLTextAreaElement | null>(null)
const MAX_DRAFT = 20000
const nearLimit = computed(() => draft.value.length > MAX_DRAFT - 1000)

function growComposer() {
  const el = composerRef.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${el.scrollHeight}px`
}
/** 中文输入法确认候选词时也会派发 Enter；不拦 isComposing 会把半句消息发出去。 */
function onComposerKeydown(e: KeyboardEvent) {
  if (e.key !== 'Enter' || e.shiftKey || e.isComposing) return
  e.preventDefault()
  void send()
}
watch(draft, () => { void nextTick(growComposer) })

// 窄屏抽屉：选会话/新增后收起，正文区回到聊天
const sidebarOpen = ref(false)
function selectLocal(id: string) {
  sidebarOpen.value = false
  void store.selectConversation(id)
}
async function createChat() {
  sidebarOpen.value = false
  try { await store.createConversation() } catch (e) { toast.error(toFriendlyMessage(e, '新增会话失败')) }
}
async function send() {
  const text = draft.value
  if (!text.trim() || store.streaming) return
  draft.value = ''
  await store.sendMessage(text)
  // 失败时把原文放回输入框：store 已用 lastFailedText 兜底供「重试」，但输入框空着
  // 会让人以为字丢了。error 在 sendMessage 开头清空过，await 后非空即本轮失败。
  if (store.error && text) draft.value = text
}
async function retry() {
  const text = store.lastFailedText
  if (text) await store.sendMessage(text)
}
/** 删除会话不可逆（后端连聊天记录一起删），且入口是 hover 才浮现的小 ×，
    与旁边的 ⋯ 相邻 —— 误触就丢数据，必须二次确认。 */
async function removeConversation(id: string) {
  const target = store.conversations.find(c => c.id === id)
  const ok = await confirm({
    message: target
      ? `删除会话「${target.title}」？聊天记录会一并删除，无法恢复。`
      : '删除这个会话？聊天记录会一并删除，无法恢复。',
    danger: true,
  })
  if (!ok) return
  try { await store.deleteConversation(id) } catch (e) { toast.error(toFriendlyMessage(e, '删除失败')) }
}
/** 远端记录与本地同一口径：都是不可逆删除，都要确认。 */
async function removeRemote(id: string) {
  const target = store.remoteConversations.find(c => c.id === id)
  const ok = await confirm({
    message: target
      ? `删除「${target.display_name || target.title}」的这条记录？无法恢复。`
      : '删除这条记录？无法恢复。',
    danger: true,
  })
  if (!ok) return
  try { await store.deleteRemoteConversation(id) } catch (e) { toast.error(toFriendlyMessage(e, '删除失败')) }
}
/** 「试一句」是对外发声：以 bot 的身份往真实 QQ 会话发一条消息，QQ 没有撤回通道，
 *  且照常占 12 小时间隔与当日配额 —— 误点就发出去一条，必须二次确认。 */
async function probeOnce() {
  const id = store.remoteActiveId
  if (!id) return
  const target = store.remoteConversations.find(c => c.id === id)
  const ok = await confirm({
    message: `往「${target?.display_name || target?.title || '这个会话'}」发一句主动消息？`
      + '对方会真的收到，且照常占 12 小时间隔与当日配额。',
  })
  if (!ok) return
  await store.probeProactive(id)
}
/** 消息流跟到底：四处触发（新消息/流式、逐条揭开、切会话、QQ 轮询）共用一份。 */
function scrollToBottom() {
  const el = messageListRef.value
  if (el) el.scrollTop = el.scrollHeight
}

watch(() => [store.messages.length, store.streamText], async () => {
  // 贴底才跟：streamText 每个 token 变一次，无条件抢滚动条会把页面一段一段往上蹿，
  // 用户上翻看上一条时还会被一次次拽回底部。判定与 QQ 轮询同一份。
  const el = messageListRef.value
  const stick = !el || shouldFollowScroll(el.scrollTop, el.clientHeight, el.scrollHeight, 48)
  await nextTick()
  if (stick) scrollToBottom()
})

const personaEditor = ref(false)
const editingPersona = ref<BotPersona | null>(null)
// 档位字典由后端给出：控件的 label 与可选项不在这里手抄，避免和提示词文案漂移。
const personaOptions = ref<BotPersonaOptions | null>(null)
// 内置表情包清单同源后端 manifest：编辑器按包分 tab 平铺，不在前端另抄一份键名。
const stickerPacks = ref<BotStickerPack[]>([])
function openPersona(p?: BotPersona) {
  editingPersona.value = p || null
  personaEditor.value = true
}
async function onPersonaSaved() {
  personaEditor.value = false
  await store.init()
  toast.success('人格已保存')
}
async function loadPersonaOptions() {
  // 两者都是编辑器辅助数据：任一失败只让对应控件降级，不挡保存。
  const [options, stickerKeys] = await Promise.allSettled([botApi.getPersonaOptions(), botApi.getStickers()])
  personaOptions.value = options.status === 'fulfilled' ? options.value : null
  stickerPacks.value = stickerKeys.status === 'fulfilled' ? stickerKeys.value : []
}
async function copyPersona(id: string) {
  try { await botApi.copyPersona(id); await store.init(); toast.success('已复制人格') } catch (e) { toast.error(toFriendlyMessage(e, '复制失败')) }
}
async function removePersona(p: BotPersona) {
  if (!await confirm({ message: `删除人格「${p.name}」？已有会话会保留人格快照和聊天记录。`, danger: true })) return
  try { await botApi.deletePersona(p.id); await store.init() } catch (e) { toast.error(toFriendlyMessage(e, '删除失败')) }
}
async function chatWith(id: string) {
  store.selectChannel('local')
  await store.selectPersona(id)
  if (!store.activeConversationId) await store.createConversation(id)
  tab.value = 'chat'
}
function modelName(id: string | null) { return id ? models.models.find(m => m.id === id)?.name || '指定模型' : '默认模型' }

/** 关系徽标：显示阶段与「离下一阶段还有多远」，让「越聊越熟」这件事可见。 */
function relationPercent(state: { progress: number }) {
  return `${Math.round(Math.min(Math.max(state.progress, 0), 1) * 100)}%`
}
function relationHint(state: { stage: string; turns: number; days_since: number | null }) {
  const base = `关系：${state.stage} · 已聊 ${state.turns} 轮`
  if (state.days_since !== null && state.days_since >= 3) {
    return `${base}（${Math.round(state.days_since)} 天没聊，熟悉度会回落一点）`
  }
  return base
}

const remoteActivePersona = computed(() => store.remoteActiveConversation?.persona || null)
const remotePersonaName = computed(() => personaName(remoteActivePersona.value) || '机器人')

// ── 远端会话自定义显示（QQ / 微信）──
// 弹窗绑「点进来的那一行」而不是当前活动会话：列表每 5 秒轮询刷新，
// 绑活动会话就可能把 A 会话的草稿写进 B。
const displayTarget = ref<BotConversation | null>(null)
const displayName = ref('')
const displayAvatar = ref('')
const displaySaving = ref(false)
const displayError = ref('')

// 打开时以该行当前值打底；空串 = 显式清除回落默认。
function openDisplay(conversation: BotConversation) {
  displayTarget.value = conversation
  displayName.value = conversation.display_name || ''
  displayAvatar.value = conversation.display_avatar || ''
  displayError.value = ''
}

async function saveDisplay() {
  const conversation = displayTarget.value
  if (!conversation) return
  displaySaving.value = true
  displayError.value = ''
  try {
    await store.updateConversationDisplay(conversation.id, { display_name: displayName.value, display_avatar: displayAvatar.value })
    displayTarget.value = null
  } catch (e) { displayError.value = toFriendlyMessage(e, '保存失败') }
  finally { displaySaving.value = false }
}

function resetDisplay() {
  displayName.value = ''
  displayAvatar.value = ''
}

// 群聊/私聊分组在视图侧算：后端只给 external_id，归类口径与 peerLabel 同源。
const REMOTE_GROUPS = [
  { label: '群聊', isGroup: true },
  { label: '私聊', isGroup: false },
] as const
const remoteGroups = computed(() =>
  REMOTE_GROUPS
    .map(g => ({
      label: g.label,
      items: store.remoteConversations.filter(c => Boolean(c.external_id?.startsWith('group:')) === g.isGroup),
    }))
    .filter(g => g.items.length),
)
// 关系是「人格 × 用户」维度：QQ 会话也归属某人格，取其关系快照补上徽标。
const remoteActiveRelation = computed(() => {
  const pid = remoteActivePersona.value?.id
  return pid ? store.relations[pid] || null : null
})
// 装饰元数据（日期分隔 + 连续合并）交给纯函数算，模板只做映射。
// 先按空行展开成气泡再装饰：同一轮的后续气泡天然算「续接」，隐头像、收间距都复用现成规则。
const localDecorated = computed(() => decorateMessages(expandBubbles(store.messages)))
const remoteDecorated = computed(() => decorateMessages(expandBubbles(store.remoteMessages)))
// 流式阶段就分条：打字时一条条冒出来，收尾换成落库消息时不会看到气泡重排。
// 标记还没变成真图前不露原文（含吐出半截的情况），否则会看到一瞬 `[表情:开心]`。
// 一个字符都还没有时留一条空气泡，「正在输入」的三个点就落在那里面。
const streamBubbles = computed(() => {
  const parts = splitBubbles(stripStickerTokens(store.streamText))
  return parts.length ? parts : ['']
})

/** 表情包图片走公开静态路由（不带 /api 前缀，登录 token 不参与图片加载）。 */
function stickerSrc(bubble: string): string {
  const key = stickerKey(bubble)
  return key ? stickerAssetUrl(key) : ''
}
/** 加载失败的表情包按消息 id 记账：内置 png 缺失或后端未就绪时（src 为空串）
 *  404，破图图标比原始标记文本更难读，回落到文本。 */
const stickerFailed = reactive(new Set<string>())
/** 消息配图按 消息id:下标 记账：bot 回复里的后端图片 URL 可能已失效，
 *  失败的那张隐藏（v-show，不动布局），同组其他图照常显示。 */
const imageFailed = reactive(new Set<string>())

// ── 在场感（P4）：多气泡投递节奏 ──
// done 落库的一轮若是多气泡，第 2~N 条按拟打字延迟逐条揭开：每条揭开前
// 显示「正在输入」。首气泡零延迟（流式已在渲染），所以不影响首字延迟。
const staged = ref<{ id: string; shown: number } | null>(null)
const stagingPaused = ref(false)
let stagingTimers: ReturnType<typeof setTimeout>[] = []

function clearStaging() {
  stagingTimers.forEach(t => { clearTimeout(t) })
  stagingTimers = []
  staged.value = null
  stagingPaused.value = false
}

function isHiddenBubble(item: { id: string; role: string; bubbleIndex: number }) {
  return !!staged.value
    && item.id === staged.value.id
    && item.role === 'assistant'
    && item.bubbleIndex >= staged.value.shown
}

watch(() => `${store.messages.length}:${store.messages[store.messages.length - 1]?.id || ''}`, () => {
  const last = store.messages[store.messages.length - 1]
  if (!last || store.streaming) { if (store.streaming) clearStaging(); return }
  if (last.role !== 'assistant') { clearStaging(); return } // 用户插话 = 打断，余下气泡立即放行
  // 这一轮刚被流式逐字演过：排程若从 shown=1 重来，等于把演完的气泡收回去重放
  if (last.id === store.lastStreamedId) { clearStaging(); return }
  if (staged.value?.id === last.id) return
  const bubbles = splitBubbles(last.content)
  if (bubbles.length < 2) { clearStaging(); return }
  clearStaging()
  staged.value = { id: last.id, shown: 1 }
  const delays = bubbleDeliveryPlan(bubbles)
  let acc = 0
  let quick = false
  if (store.pacing === 'hesitate') {
    // 欲言又止：打字出现 → 停一下 → 再出现，然后才开讲
    stagingTimers.push(setTimeout(() => { stagingPaused.value = true }, 600))
    stagingTimers.push(setTimeout(() => { stagingPaused.value = false }, 1150))
    acc = 1400
  } else if (store.pacing === 'eager') {
    // 兴冲冲：不演停顿，气泡间的等待也收短——想快点说出来
    quick = true
  }
  // relief（有点别扭但在缓和）与默认共用正常节奏：不演停顿即可
  for (let i = 1; i < bubbles.length; i++) {
    acc += quick ? Math.round(delays[i] * 0.6) : delays[i]
    const target = i + 1
    stagingTimers.push(setTimeout(() => {
      if (staged.value?.id === last.id) staged.value = { id: last.id, shown: target }
    }, acc))
  }
})

const stagingTyping = computed(() => {
  if (!staged.value || stagingPaused.value) return false
  const last = store.messages[store.messages.length - 1]
  if (!last || last.id !== staged.value.id) return false
  return splitBubbles(last.content).length > staged.value.shown
})

// 逐条揭开时也要跟到底（既有的滚动 watcher 只盯 messages 长度，盯不到揭开）
watch(() => staged.value?.shown, async () => {
  const el = messageListRef.value
  const stick = !el || shouldFollowScroll(el.scrollTop, el.clientHeight, el.scrollHeight, 48)
  await nextTick()
  if (stick) scrollToBottom()
})

// 图片灯箱：本地/历史消息里的图片点开放大，不跳转、不外发。
const lightboxUrl = ref('')
function openLightbox(url: string) { lightboxUrl.value = url }

// 渠道共一份列表：远程（QQ / 微信）读的是只读记录，本地读的是自己的会话，气泡规则只有一套。
const messageList = computed(() => (store.isRemote ? remoteDecorated.value : localDecorated.value))
// 思考开关只裁决本地会话：后端只在 local 通道落 reasoning，远程记录没有思考块可显示，
// 拿本地选中人格的开关去判远程那一侧只会张冠李戴（两边可能不是同一个人格）。
const thinkingOn = computed(() => !store.isRemote && Boolean(store.activePersona?.enable_thinking))

/** 头像按「哪一侧」取：bot = 当前应答人格，人 = 本地是你、远程是对方。 */
function bubbleAvatar(message: { role: string }) {
  if (message.role !== 'user') return store.isRemote ? remoteActivePersona.value?.avatar : store.activePersona?.avatar
  return store.isRemote ? store.remoteActiveConversation?.display_avatar : store.userAvatar
}

/** 说话人显示名，同一口径：真人用他自己的显示名（远程拿不到真名时用会话标题兜底），bot 用人格名。 */
function speakerLabel(message: { role: string }) {
  if (message.role !== 'user') return store.isRemote ? remotePersonaName.value : personaName(store.activePersona) || 'Bot'
  if (!store.isRemote) return '你'
  const conversation = store.remoteActiveConversation
  return conversation?.display_name || conversation?.title || '对方'
}

function remoteRowHint(conversation: BotConversation) {
  return `${peerLabel(conversation.external_id)} · 最后消息 ${formatLocalDateTime(conversation.updated_at)}`
}

async function selectRemote(id: string) {
  sidebarOpen.value = false
  await store.selectRemoteConversation(id)
  await nextTick()
  scrollToBottom()
}

let remoteTimer: ReturnType<typeof setInterval> | undefined

function stopRemotePolling() {
  if (remoteTimer) {
    clearInterval(remoteTimer)
    remoteTimer = undefined
  }
}

async function refreshRemoteChat() {
  // 贴底判定复用任务台的共享件：用户上翻看记录时，轮询刷新不许抢滚动条
  const el = messageListRef.value
  const stick = !el || shouldFollowScroll(el.scrollTop, el.clientHeight, el.scrollHeight, 48)
  await store.refreshRemote()
  if (stick) {
    await nextTick()
    scrollToBottom()
  }
}

watch([tab, () => store.channel], () => {
  sidebarOpen.value = false
  stopRemotePolling()
  if (tab.value !== 'chat' || !store.isRemote) return
  void refreshRemoteChat()
  remoteTimer = setInterval(() => { void refreshRemoteChat() }, 5000)
})

onMounted(async () => {
  await Promise.all([store.init(), models.fetchModels(), loadPersonaOptions()])
})
onUnmounted(() => { stopRemotePolling(); store.stopGenerating(); clearStaging() })
</script>

<style scoped>
.bot-view { --bubble-radius: calc(var(--radius-lg) * 2); --send-grad-hi: #ffffff; /* 发送钮渐变高光端：纯白，跨主题不变（局部令牌，改色只改这里） */ height: 100%; display: flex; flex-direction: column; background: var(--canvas-bg); color: var(--text-primary); overflow: hidden; }
.bot-header { flex: 0 0 auto; display: flex; align-items: center; justify-content: space-between; gap: var(--spacing-16); padding: var(--spacing-20) var(--padding) var(--spacing-12); border-bottom: 1px solid var(--divider-primary); }
.brand { min-width: 0; display: flex; align-items: center; gap: var(--spacing-10); }
/* 窄屏抽屉开关：默认不渲染（宽屏侧栏常驻），≤700px 才由媒体查询放出 */
.sidebar-toggle { display: none; }
/* 品牌名读 --page-title-size：variables.css 里它是「版面」令牌（主题不得覆盖），
   全站页面标题都收敛到它，bot 的 22px 是漏迁移的那一个。 */
h1, h2, h3, p { margin: 0; } h1 { font-size: var(--page-title-size); letter-spacing: -.5px; } .bot-tabs { display: flex; gap: var(--spacing-2); padding: 3px; border: 1px solid var(--border-subtle); border-radius: var(--radius-lg); background: var(--bg-input); }
.bot-tabs button { border: 0; border-radius: var(--radius-sm); background: transparent; color: var(--text-secondary); padding: var(--spacing-6) var(--padding); font-size: inherit; cursor: pointer; transition: color var(--transition-fast), background var(--transition-fast); }
.bot-tabs button:hover { color: var(--text-primary); }
.bot-tabs button.active { background: var(--bg-elevated); color: var(--text-primary); box-shadow: var(--shadow-sm); }
.chat-layout { flex: 1; min-height: 0; display: grid; grid-template-columns: 232px minmax(0, 1fr); }
.chat-sidebar { position: relative; min-height: 0; display: flex; flex-direction: column; padding: var(--spacing-16) var(--spacing-12); border-right: 1px solid var(--divider-primary); overflow: hidden; }
.chat-sidebar::before { content: ''; position: absolute; inset: 0 0 auto 0; height: 200px; background: radial-gradient(72% 100% at 50% 0%, color-mix(in srgb, var(--accent-primary) 10%, transparent), transparent 72%); pointer-events: none; }
.chat-sidebar > * { position: relative; }
.channel-switch { display: flex; gap: var(--spacing-2); margin: 0 0 var(--spacing-12); padding: 3px; border: 1px solid var(--border-subtle); border-radius: var(--radius-pill); background: var(--bg-input); }
.channel-switch button { flex: 1; border: 0; border-radius: var(--radius-pill); background: transparent; color: var(--text-secondary); padding: 5px 0; font-family: var(--font-spec); font-size: 1.0769rem; cursor: pointer; transition: color var(--transition-fast), background var(--transition-fast); }
.channel-switch button:hover { color: var(--text-primary); }
.channel-switch button.active { background: var(--bg-elevated); color: var(--text-primary); box-shadow: var(--shadow-sm); }
.new-chat { width: 100%; margin: 0 0 var(--spacing-16); justify-content: center; border-radius: var(--radius-pill); }
.new-chat:hover:not(:disabled) { border-color: var(--accent-primary); }
/* 与 .conversation-main 的水平 padding 对齐：标签和它下方列表项的文字左缘同一垂线，
   各抄 6px 时标签会比列表项更靠左 6px。 */
.history-label { padding: 0 var(--spacing-12) var(--spacing-8); color: var(--text-tertiary); font-family: var(--font-spec); font-size: 1rem; }
.conversation-list { overflow-y: auto; min-height: 0; display: flex; flex-direction: column; gap: var(--spacing-2); }
.conversation { display: flex; align-items: center; border-radius: var(--radius-lg); transition: background var(--transition-fast), box-shadow var(--transition-fast); }
/* 行内按钮不被 stretch 拉伸：它只占内容尺寸，× 的点击区域才保持方正 */
.conversation .icon-button { align-self: center; }
.conversation:hover { background: var(--bg-hover); }
.conversation.active { background: var(--bg-elevated); box-shadow: var(--shadow-sm); }
.conversation-main { flex: 1; min-width: 0; display: flex; flex-direction: column; align-items: flex-start; gap: 3px; border: 0; background: transparent; color: var(--text-primary); padding: 9px var(--spacing-12); cursor: pointer; text-align: left; }
.conversation-main span { max-width: 100%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; } .conversation-main small { color: var(--text-tertiary); font-family: var(--font-spec); font-size: 1rem; }
.conv-title-text { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
/* 群聊/私聊分组标题：只在两组都有时才出现，轻到不抢会话名。 */
.conv-group-label { padding: var(--spacing-6) var(--spacing-12) var(--spacing-2); color: var(--text-tertiary); font-family: var(--font-spec); font-size: 1rem; }
/* 远端行收成一行：名字吃剩余宽度。代号与最后消息时间不进正文 ——
   250px 窄栏里第二段必然折行，行高忽高忽低，挪进 title。 */
.conversation-main.conv-single { flex-direction: row; align-items: center; gap: var(--spacing-6); }
/* 侧栏会话的对方头像：只显示自定义上传图，没设就留空 —— 圆裁、不暴露真实资料、不自造图案。 */
.conv-peer-avatar { flex: 0 0 auto; width: 26px; height: 26px; border-radius: 50%; overflow: hidden; }
.sidebar-empty, .sidebar-error { margin: var(--spacing-4) 0 0; padding: 0 var(--spacing-12); color: var(--text-tertiary); font-family: var(--font-spec); font-size: 1rem; line-height: var(--line-height-relaxed); }
.sidebar-error { color: var(--danger-text); }
.icon-button { flex: 0 0 auto; border: 0; background: transparent; color: var(--text-tertiary); cursor: pointer; padding: 5px var(--spacing-8); font-family: var(--font-spec); font-size: 1.3077rem; opacity: 0; transition: opacity var(--transition-fast), color var(--transition-fast); } .conversation:hover .icon-button, .conversation:focus-within .icon-button { opacity: 1; } .icon-button:hover { color: var(--danger-text); }
@media (hover: none) { .icon-button { opacity: 1; } }
.chat-main { position: relative; min-width: 0; min-height: 0; display: flex; flex-direction: column; }
.chat-main::before { content: ''; position: absolute; inset: 0 0 auto 0; height: 240px; background: radial-gradient(78% 100% at 50% 0%, color-mix(in srgb, var(--accent-primary) 14%, transparent), transparent 70%); pointer-events: none; }
.chat-main > * { position: relative; }
/* 标题栏与消息区、输入框共用同一个 760px 居中公式：三者必须对齐成同一列，
   否则宽屏下标题靠左 24px、气泡靠左 100px，视觉上是错位的。 */
.chat-titlebar { display: flex; align-items: center; gap: var(--spacing-10); padding: var(--spacing-12) max(var(--spacing-24), calc((100% - 760px) / 2)) var(--spacing-8); }
.chat-titlebar .persona-avatar { width: 32px; height: 32px; flex: 0 0 32px; display: grid; place-items: center; border-radius: 50%; font-family: var(--font-spec); font-size: 1.1538rem; }
.chat-titlebar div { display: flex; flex-direction: column; gap: var(--spacing-2); } .chat-titlebar strong { font-family: var(--font-spec); font-size: 1rem; } .chat-titlebar small { color: var(--text-tertiary); font-family: var(--font-spec); font-size: 1rem; }
/* 关系徽标：阶段 + 到下一阶段的进度条。它存在的意义是让「越聊越熟」可见，
   所以进度条必须窄而低对比，不能抢走对话本身的注意力。 */
.relation-chip { margin-left: auto; display: inline-flex; align-items: center; gap: var(--spacing-6); padding: 3px var(--spacing-10); border: 1px solid var(--border-subtle); border-radius: var(--radius-pill); background: color-mix(in srgb, var(--accent-primary) 8%, transparent); color: var(--accent-text); font-family: var(--font-spec); font-size: 1rem; white-space: nowrap; }
.relation-chip.small { padding: var(--spacing-2) var(--spacing-8); font-family: var(--font-spec); font-size: 0.9231rem; }
.relation-bar { width: 34px; height: 3px; flex: 0 0 34px; border-radius: var(--radius-pill); background: color-mix(in srgb, var(--accent-primary) 20%, transparent); overflow: hidden; }
.relation-bar b { display: block; height: 100%; background: var(--accent-primary); transition: width .3s ease; }
.bot-messages { flex: 1; min-height: 0; overflow-y: auto; display: flex; flex-direction: column; padding: var(--spacing-10) max(var(--spacing-24), calc((100% - 760px) / 2)) var(--spacing-8); }
.chat-empty { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; color: var(--text-secondary); } .chat-empty h2 { color: var(--text-primary); font-family: var(--font-spec); font-size: 1.5385rem; } .chat-empty p { margin-top: var(--spacing-8); font-family: var(--font-spec); font-size: 1rem; } .chat-empty .btn { margin-top: var(--spacing-16); }
/* 基准取自 QQ 记录那套气泡：人格说的话用强调色（那才是你在读的内容），人说的话走中性卡片。
   尾巴朝自己这侧：bot 在左收左下、人在右收右下。 */
.greeting { align-self: flex-start; max-width: 82%; margin-bottom: var(--spacing-16); padding: var(--spacing-12) var(--spacing-14); border: 1px solid color-mix(in srgb, var(--accent-primary) 24%, transparent); border-radius: var(--bubble-radius) var(--bubble-radius) var(--bubble-radius) var(--radius-sm); background: color-mix(in srgb, var(--accent-primary) 12%, transparent); box-shadow: none; color: var(--text-secondary); line-height: var(--line-height-loose); white-space: pre-wrap; }
/* 加载占位刻意不沿用气泡外观：带边框会被读成「已经发出的一条消息」。
   它是过渡态，用中性的居中行 + 呼吸点表达「正在来」。 */
.loading-greeting { align-self: center; display: flex; align-items: center; gap: var(--spacing-8); max-width: none; margin: var(--spacing-24) 0; padding: 0; border: 0; border-radius: 0; background: transparent; color: var(--text-tertiary); font-size: 1rem; line-height: var(--line-height-none); }
.loading-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--text-tertiary); animation: greeting-pulse 1.2s ease-in-out infinite; }
@keyframes greeting-pulse { 0%, 100% { opacity: .3; } 50% { opacity: 1; } }
@media (prefers-reduced-motion: reduce) { .loading-dot { animation: none; opacity: .6; } }
/* 远端那一份借用了 .qq-empty（它靠 margin:auto 在 column flex 里双向居中），
   而 .loading-greeting 的 margin 会把它顶到上方 —— 这里把居中改回来。 */
.qq-empty.loading-greeting { align-self: auto; margin: auto; }
.bot-message { display: flex; align-items: flex-start; gap: 9px; max-width: 82%; margin-bottom: var(--spacing-10); }
.bot-message.assistant { align-self: flex-start; } .bot-message.user { align-self: flex-end; }
/* 用户/对方气泡靠右，头像跟着排在气泡右侧；bot 在左，头像在气泡左侧。 */
.bot-message.user .msg-avatar { order: 2; }
.msg-avatar { width: 26px; height: 26px; flex: 0 0 26px; display: grid; place-items: center; border-radius: 50%; font-family: var(--font-spec); font-size: 0.9231rem; }
.message-content { padding: var(--spacing-10) var(--spacing-14); border: 1px solid color-mix(in srgb, var(--accent-primary) 24%, transparent); border-radius: var(--bubble-radius) var(--bubble-radius) var(--bubble-radius) var(--radius-sm); background: color-mix(in srgb, var(--accent-primary) 12%, transparent); box-shadow: none; line-height: var(--line-height-loose); white-space: pre-wrap; overflow-wrap: anywhere; }
.bot-message.user .message-content { border-color: var(--border-subtle); border-radius: var(--bubble-radius) var(--bubble-radius) var(--radius-sm) var(--bubble-radius); background: var(--bg-elevated); box-shadow: var(--shadow-sm); }
.reasoning { margin: 0 0 var(--spacing-6); border-radius: var(--radius-sm); background: var(--bg-input); font-family: var(--font-spec); font-size: 1rem; }
.reasoning summary { cursor: pointer; padding: var(--spacing-4) var(--spacing-8); color: var(--text-tertiary); list-style: none; }
.reasoning summary::-webkit-details-marker { display: none; }
.reasoning-body { padding: 0 var(--spacing-8) var(--spacing-6); color: var(--text-secondary); line-height: var(--line-height-relaxed); white-space: pre-wrap; overflow-wrap: anywhere; }
/* 气泡只有一套规则：方向、配色与 meta 对齐都按角色决定（bot 在左、人在右），
   本地与 QQ 记录同形。头像侧由 .msg-avatar 的 order 决定（user 通用规则给 order:2 → 头像在气泡右）。 */
/* 弹窗内容：BaseModal 的 body 已给 padding 与纵向间距，这里只管控件自身。
   显示名走 AvatarPicker 的 #fields 插槽，与头像同一栏，不再另起一行。 */
.display-field { display: flex; flex-direction: column; gap: var(--spacing-6); color: var(--text-secondary); font-family: var(--font-spec); font-size: 1.0769rem; }
.display-field input { border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); background: var(--bg-base); color: var(--text-primary); height: var(--control-h); padding: 0 var(--padding); font-family: var(--font-spec); font-size: 1.0769rem; }
.display-field input:focus { border-color: var(--accent-primary); outline: none; box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent-primary) 16%, transparent); }
.form-error { color: var(--danger-text); font-family: var(--font-spec); font-size: 1rem; }
/* 重置是整表单级的动作，和取消/保存同一层；margin-right:auto 把它推到左端 */
.display-reset { margin-right: auto; }
/* 行右侧的 ⋯ 默认藏起来：hover 淡入 / 触屏常显的行为由 .icon-button 统一提供
  （该元素同时挂 icon-button conv-menu 两个类），这里不再重复一份。 */
.msg-body { min-width: 0; display: flex; flex-direction: column; align-items: flex-start; gap: var(--spacing-2); }
.bot-message.user .msg-body { align-items: flex-end; }
.msg-meta { color: var(--text-tertiary); font-family: var(--font-spec); font-size: 1rem; }
/* 日期分隔线：居中淡色小字，两侧渐隐细线，不打断阅读节奏。 */
.day-divider { align-self: center; display: flex; align-items: center; gap: var(--spacing-10); margin: var(--spacing-12) 0 var(--spacing-10); color: var(--text-tertiary); font-family: var(--font-spec); font-size: 1rem; }
.day-divider::before, .day-divider::after { content: ''; width: 44px; height: 1px; background: linear-gradient(90deg, transparent, var(--border-subtle), transparent); }
/* 三档间距：同轮连发 4px（一眼是连着发的）、同一人另起一轮 8px、换人 10px。
   头像在连发时隐去重复，说话人那行按「轮」标（见模板的 bubbleIndex === 0）。 */
.bot-message.cont { margin-bottom: var(--spacing-4); }
.bot-message.cont.turn-start { margin-bottom: var(--spacing-8); }
.bot-message.cont .msg-avatar { visibility: hidden; }
.bot-message.cont .message-content { border-radius: var(--radius-sm); }
/* 段落首尾外边距在气泡里归零：marked 的 <p> 自带 0.6em，落在气泡 padding 里
   会把一行字撑成 60px 高的框；拆成多条气泡后每条都吃一遍，必须清掉。 */
.message-content :deep(.markdown-body) > :first-child { margin-top: 0; }
.message-content :deep(.markdown-body) > :last-child { margin-bottom: 0; }
.qq-empty { margin: auto; color: var(--text-secondary); font-family: var(--font-spec); font-size: 1.0769rem; }
.typing-dots { display: inline-flex; align-items: center; gap: var(--spacing-4); padding: 3px 0; min-height: 1.7em; }
.typing-dots i { width: 5px; height: 5px; border-radius: 50%; background: var(--text-tertiary); animation: bot-bob 1.2s ease-in-out infinite; }
.typing-dots i:nth-child(2) { animation-delay: .15s; } .typing-dots i:nth-child(3) { animation-delay: .3s; }
/* 兴冲冲（eager）：三个点跳得更快，演出「有话憋不住」的节奏 */
.typing-dots.eager i { animation-duration: .7s; }
.typing-dots.eager i:nth-child(2) { animation-delay: .1s; } .typing-dots.eager i:nth-child(3) { animation-delay: .2s; }
@keyframes bot-bob { 0%, 60%, 100% { transform: translateY(0); opacity: .55; } 30% { transform: translateY(-3px); opacity: 1; } }
@media (prefers-reduced-motion: reduce) { .typing-dots i { animation: none; } }
.sr-only { position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; border: 0; }
.chat-error { display: flex; align-items: center; justify-content: space-between; gap: var(--spacing-12); margin: 0 max(var(--spacing-24), calc((100% - 760px) / 2)) var(--spacing-8); padding: var(--spacing-10) var(--spacing-12); border: 1px solid var(--danger-border); border-radius: var(--radius-sm); background: var(--danger-bg); color: var(--danger-text); font-family: var(--font-spec); font-size: 1.0769rem; line-height: var(--line-height-relaxed); } .chat-error span { min-width: 0; overflow-wrap: anywhere; }
/* 只读提示条与消息区、输入框同列：三者共用 760px 居中公式 */
.readonly-bar { display: flex; flex-direction: column; align-items: center; gap: var(--spacing-8); margin: 0; padding: var(--spacing-8) max(var(--spacing-24), calc((100% - 760px) / 2)) var(--spacing-12); color: var(--text-tertiary); font-size: 0.7692rem; text-align: center; }
.probe-note { max-width: 760px; line-height: var(--line-height-relaxed); overflow-wrap: anywhere; }
.chat-composer { position: relative; display: flex; align-items: center; gap: var(--spacing-8); margin: 0 max(var(--spacing-24), calc((100% - 760px) / 2)) var(--spacing-20); padding: var(--spacing-6) var(--spacing-6) var(--spacing-6) var(--spacing-16); border: 1px solid var(--border-subtle); border-radius: var(--radius-pill); background: var(--bg-elevated); box-shadow: var(--shadow-lg); transition: border-color var(--transition-fast), box-shadow var(--transition-fast); }
.chat-composer:focus-within { border-color: var(--accent-primary); box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent-primary) 16%, transparent), var(--shadow-lg); }
.composer-input { flex: 1; min-width: 0; display: block; max-height: 32vh; overflow-y: auto; border: 0; outline: 0; resize: none; background: transparent; color: var(--text-primary); padding: var(--spacing-8) 0; font-family: var(--font-spec); font-size: 1.1538rem; line-height: var(--line-height-relaxed); caret-color: var(--accent-primary); }
.composer-input.with-count { padding-bottom: var(--spacing-20); }
.composer-input::placeholder { color: var(--text-tertiary); }
.composer-count { position: absolute; left: var(--spacing-16); bottom: var(--spacing-4); color: var(--text-tertiary); font-family: var(--font-spec); font-size: 1rem; font-variant-numeric: tabular-nums; pointer-events: none; }
.composer-count.full { color: var(--danger-text); }
.composer-send { width: 32px; height: 32px; flex: 0 0 32px; display: inline-flex; align-items: center; justify-content: center; padding: 0; border: 0; border-radius: 50%; background: linear-gradient(150deg, var(--accent-primary), color-mix(in srgb, var(--accent-primary) 60%, var(--send-grad-hi))); color: var(--accent-on); cursor: pointer; box-shadow: 0 2px 8px color-mix(in srgb, var(--accent-primary) 35%, transparent); transition: filter var(--transition-fast), background var(--transition-fast), box-shadow var(--transition-fast); }
.composer-send:hover:not(:disabled) { filter: brightness(1.06); } .composer-send:disabled { background: var(--bg-active); color: var(--text-tertiary); cursor: default; box-shadow: none; } .composer-send svg { width: 15px; height: 15px; }
.composer-send.stop { background: var(--danger-bg); color: var(--danger-text); box-shadow: none; } .composer-send.stop:hover:not(:disabled) { filter: none; background: var(--danger-border); }
.persona-page { flex: 1; min-height: 0; overflow-y: auto; display: flex; flex-direction: column; padding: var(--spacing-24) var(--padding); }
/* 空状态双向居中，且只在无人格时占满；有列表时它不渲染，不影响网格 */
.persona-empty { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: var(--spacing-16); }
.persona-empty p { max-width: 420px; color: var(--text-tertiary); font-family: var(--font-spec); font-size: 1.0769rem; line-height: var(--line-height-loose); text-align: center; } .section-heading { display: flex; justify-content: space-between; align-items: center; margin-bottom: var(--spacing-20); } .section-heading h3 { font-family: var(--font-spec); font-size: var(--page-title-size); }
/* persona-page 是 flex column：网格与标题都不许被纵向压缩，否则长列表塌高 */
.section-heading, .persona-grid { flex: 0 0 auto; }
.persona-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: var(--spacing-16); } .persona-card { display: flex; flex-direction: column; padding: var(--padding); border: 1px solid var(--border-subtle); border-radius: var(--radius-lg); background: var(--bg-elevated); }
.persona-card-head { display: flex; align-items: center; gap: var(--spacing-12); } .persona-large-avatar { width: 44px; height: 44px; flex: 0 0 44px; display: grid; place-items: center; border-radius: 50%; font-family: var(--font-spec); font-size: 2.4615rem; } .persona-card-head h3 { margin-bottom: var(--spacing-4); font-family: var(--font-spec); font-size: 1.2308rem; } .persona-card-head div span { color: var(--text-tertiary); font-family: var(--font-spec); font-size: 1rem; }
/* 默认人格：列表置顶、渠道迁移兜底、不可删除。标记跟名字同一行，不另起一个信息块。 */
.default-chip { margin-left: var(--spacing-6); padding: 1px 7px; border-radius: var(--radius-pill); background: color-mix(in srgb, var(--accent-primary) 12%, transparent); color: var(--accent-text); font-family: var(--font-spec); font-size: 0.9231rem; font-weight: 500; vertical-align: 3px; white-space: nowrap; }
/* 卡片定高：性格截两行、开场白一行占位 —— 长文案不撑爆网格，卡片高度不随内容漂 */
.personality { flex: 1; margin: var(--spacing-20) 0 var(--spacing-12); color: var(--text-secondary); font-family: var(--font-spec); font-size: 1rem; line-height: var(--line-height-loose); white-space: pre-wrap; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; min-height: 3.4em; } .persona-greeting { margin-bottom: var(--spacing-16); color: var(--text-tertiary); font-family: var(--font-spec); font-size: 1.0769rem; line-height: var(--line-height-relaxed); min-height: 1.6em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.persona-actions { display: flex; flex-wrap: wrap; gap: var(--spacing-6); }
.msg-images { display: flex; flex-wrap: wrap; gap: var(--spacing-6); margin-bottom: var(--spacing-6); }
.msg-image { max-width: 200px; max-height: 200px; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); object-fit: contain; cursor: zoom-in; transition: filter var(--transition-fast), transform var(--transition-fast); }
.msg-image:hover { filter: brightness(1.06); transform: translateY(-1px); }
/* 表情包是一张图而不是一句话：不带气泡底色与内边距，图本身就是这条消息。 */
.message-content.sticker-only { padding: 0; border: 0; background: transparent; box-shadow: none; }
.msg-sticker { display: block; width: 128px; height: 128px; border-radius: var(--radius-sm); object-fit: contain; cursor: zoom-in; transition: filter var(--transition-fast), transform var(--transition-fast); }
.msg-sticker:hover { filter: brightness(1.06); transform: translateY(-1px); }
/* 窄屏（规范档 ≤768）：侧栏收成抽屉，点「会话」拉出，选完/点遮罩收起，聊天区拿满整行；头部内边距同步收一档。原来 850/700 两级散点已归并到这一档。 */
@media (max-width: 767.98px) {
  .chat-layout { position: relative; grid-template-columns: minmax(0, 1fr); }
  .bot-header { padding: var(--spacing-16); }
  .chat-sidebar {
    position: absolute; top: 0; bottom: 0; left: 0; z-index: 6;
    width: min(78vw, 280px);
    background: var(--canvas-bg);
    box-shadow: var(--shadow-lg);
    transform: translateX(-102%);
    transition: transform var(--transition-fast);
  }
  .chat-layout.sidebar-open .chat-sidebar { transform: none; }
  /* 遮罩读 --scrim：它是「浮层遮罩」的专名令牌，各主题自持色温（浅色 16%、
     手记 14% 暖墨）。写死纯黑 32% 会在浅色/手记主题下压出一片不协调的灰。 */
  .sidebar-backdrop { position: absolute; inset: 0; z-index: 5; background: var(--scrim); backdrop-filter: blur(2px); }
  .sidebar-toggle { display: inline-flex; }
}
@media (prefers-reduced-motion: reduce) { .chat-sidebar { transition: none; } }
</style>
