/**
 * 首页「本轮脱离 SSH」入口守卫：菜单项 + chip + 逐轮消费三处同源。
 * 证伪：删掉菜单项或 chip → 红。
 *
 * HomeComposer 依赖大量 store/composable，无组件测试环境（未装 @vue/test-utils），
 * 与同目录其余守卫一致走 ?raw 源码形状守卫；逐轮消费行为由 ssh-ai-target.test.ts 覆盖。
 */
import { describe, expect, it } from 'vitest'
import rawComposer from './HomeComposer.vue?raw'
import rawStore from '@/stores/ssh-ai.ts?raw'

const composer = rawComposer.replace(/\r\n/g, '\n')
// 模板内含多个嵌套 <template v-if>，闭合必须用最后一个 </template>
const template = composer.slice(composer.indexOf('<template>'), composer.lastIndexOf('</template>'))
const script = composer.slice(composer.indexOf('<script setup'), composer.indexOf('</script>'))
const store = rawStore.replace(/\r\n/g, '\n')

describe('HomeComposer 逐轮脱离 SSH 入口', () => {
  it('执行落点 kind 菜单提供「本轮脱离 SSH」项，带勾选态与收起动作', () => {
    const at = template.indexOf('<span class="ol">本轮脱离 SSH</span>')
    expect(at, 'kind 菜单缺少本轮脱离 SSH 项').toBeGreaterThan(-1)
    const tag = template.slice(template.lastIndexOf('<button', at), template.indexOf('>', at))
    expect(tag).toContain('@click="toggleDetachSshNextRun"')
    expect(tag).toContain(':class="{ current: sshAi.detachSshNextRun }"')
    expect(template).toContain('v-if="sshAi.detachSshNextRun" class="tick"')
  })

  it('启用后 chips 行渲染可取消的「脱离 SSH」chip，并让出 placeholder', () => {
    const at = template.indexOf('<span>脱离 SSH</span>')
    expect(at, 'chips 行缺少脱离 SSH chip').toBeGreaterThan(-1)
    const tag = template.slice(template.lastIndexOf('<button', at), template.indexOf('>', at))
    expect(tag).toContain('v-if="sshAi.detachSshNextRun"')
    expect(tag).toContain('sshAi.toggleDetachSshNextRun()')
    expect(script).toContain('sshAi.detachSshNextRun,')
    expect(script).toContain('function toggleDetachSshNextRun()')
  })

  it('发送装配消费开关：不传 sshSessionId 且显式禁后端沿用缓存', () => {
    expect(store).toContain('const detachSsh = detachSshNextRun.value')
    expect(store).toContain('detachSshNextRun.value = false')
    expect(store).toContain('sshSessionId: detachSsh ? undefined :')
    expect(store).toContain('...(detachSsh ? { inheritSshSession: false } : {})')
  })
})
