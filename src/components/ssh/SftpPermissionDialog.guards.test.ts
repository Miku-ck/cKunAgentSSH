/**
 * SftpPermissionDialog 形状守卫。
 *
 * 没有组件测试环境（同 SftpPane.ui.guards 口径），钉的是「用户可感知的决策」：
 * 面板必须给出可行动的诊断（目录属主/权限/当前用户三对照）、chmod 入口只在
 * 「我是属主且缺写位」时可用、sudo 密码只走当次写入不落盘。
 */
import rawSrc from './SftpPermissionDialog.vue?raw'
import { describe, expect, it } from 'vitest'

const src = rawSrc.replace(/\r\n/g, '\n')

describe('SftpPermissionDialog 诊断与动作', () => {
  it('摆出目录 / 属主 / 当前用户三组对照，并解释失败原因', () => {
    for (const key of ['所在目录', '目录权限', '目录属主', '当前用户']) {
      expect(src, `缺少诊断项 ${key}`).toContain(key)
    }
    expect(src).toContain('diagnosis')
    // root 属主与普通属主分开建议（这是普通用户最常见的两种格子）
    expect(src).toContain('st.uid === 0')
    expect(src).toContain('你是目录属主但缺写权限')
  })

  it('说明 sudo 校验的是当前账号密码还是 root 密码，并取到账号名', () => {
    expect(src).toContain('id -un; id -u; id -g')
    expect(src).toContain('targetpw')
    expect(src).toContain('username')
  })

  it('chmod 入口有属主判据，不是常驻可点', () => {
    expect(src).toContain('const canChmod = computed(')
    expect(src).toContain('st.uid === currentUid.value')
    expect(src).toContain(':disabled="busy || !canChmod"')
  })

  it('sudo 密码只经 IPC 当次写入，不留存、不回显命令', () => {
    expect(src).toContain('api.sftpSudoWriteFile(props.sshSessionId, props.path, props.content, password.value)')
    expect(src).not.toContain('localStorage')
    expect(src).not.toContain('sessionStorage')
    // 默认掩码，眼睛按钮只切显示不回显到命令里
    expect(src).toContain(":type=\"showPassword ? 'text' : 'password'\"")
    expect(src).toContain('@click="showPassword = !showPassword"')
  })

  it('重试与普通保存复用编辑器 save()，不另开一条写入路径', () => {
    expect(src).toContain("emit('retry')")
    // 提权成功由编辑器统一收口（标记已保存、清脏标）
    expect(src).toContain("emit('saved')")
  })
})
