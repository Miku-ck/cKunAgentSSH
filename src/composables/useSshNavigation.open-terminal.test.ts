/**
 * SFTP 右键「在此打开终端」的落点决策守卫。
 *
 * 远端三条优先级：SFTP 借用的那条终端会话 → 同连接已开的远程会话 → 按归属连接
 * 新建（走 connectRemote 的既有口径）。本地侧 PTY 原生 cwd，新开一条落目录终端。
 * 守的是「不重复建连」与「cd 落在哪条会话上」这两件事。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useSSHStore, type SSHConnection, type TerminalSession } from '@/stores/ssh'
import { useSftpStore } from '@/stores/sftp'
import { useToastStore } from '@/stores/toast'
import { DEFAULT_LOCAL_SHELL } from '@/stores/exec-target'

const { useSshNavigation } = await import('@/composables/useSshNavigation')

const CONN = { id: 'conn-1', name: 'web-03', host: '10.0.0.1' } as SSHConnection

function remoteSession(id: string, connectionId?: string): TerminalSession {
  return {
    id,
    name: id,
    type: 'remote',
    shell: 'root@h',
    connectionId,
    createdAt: Date.now(),
  }
}

function mount() {
  setActivePinia(createPinia())
  const ssh = useSSHStore()
  const sftp = useSftpStore()
  const nav = useSshNavigation(() => {}, {})
  return { ssh, sftp, nav }
}

describe('openTerminalAt', () => {
  beforeEach(() => {
    vi.useFakeTimers()
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('远端：SFTP 借用的终端会话优先，切过去并 cd，不新建连接', async () => {
    const { ssh, sftp, nav } = mount()
    sftp.sshSessionId = 't1'
    sftp.activeConnectionId = 'conn-1'
    ssh.sessions = [remoteSession('t1', 'conn-1')]
    const cd = vi.spyOn(ssh, 'cdRemote')
    const connect = vi.spyOn(ssh, 'connectRemote')
    const sw = vi.spyOn(ssh, 'switchSession')

    await nav.openTerminalAt('remote', '/var/www/app')

    expect(sw).toHaveBeenCalledWith('t1')
    expect(cd).toHaveBeenCalledWith('t1', '/var/www/app')
    expect(connect).not.toHaveBeenCalled()
    expect(nav.terminalVisible.value).toBe(true)
    expect(nav.activeNavPage.value).toBe('home')
  })

  it('远端：没有借用关系时，同连接已开的远程会话也算当前终端', async () => {
    const { ssh, sftp, nav } = mount()
    sftp.sshSessionId = 'sftp-only-id'
    sftp.activeConnectionId = 'conn-1'
    ssh.sessions = [remoteSession('t2', 'conn-1')]
    const cd = vi.spyOn(ssh, 'cdRemote')
    const connect = vi.spyOn(ssh, 'connectRemote')

    await nav.openTerminalAt('remote', '/opt')

    expect(cd).toHaveBeenCalledWith('t2', '/opt')
    expect(connect).not.toHaveBeenCalled()
  })

  it('远端：既无借用也无同连接会话时，按归属连接新建后再 cd', async () => {
    const { ssh, sftp, nav } = mount()
    sftp.sshSessionId = 'sftp-only-id'
    sftp.activeConnectionId = 'conn-1'
    ssh.sessions = []
    ssh.connections = [CONN]
    const cd = vi.spyOn(ssh, 'cdRemote')
    vi.spyOn(ssh, 'connectRemote').mockResolvedValue('new-1')

    await nav.openTerminalAt('remote', '/srv')

    expect(cd).toHaveBeenCalledWith('new-1', '/srv')
  })

  it('远端：找不到归属连接配置时提示，不静默失败', async () => {
    const { ssh, sftp, nav } = mount()
    sftp.sshSessionId = 'sftp-only-id'
    sftp.activeConnectionId = 'missing-conn'
    ssh.sessions = []
    ssh.connections = []
    const err = vi.spyOn(useToastStore(), 'error').mockReturnValue(0)
    const connect = vi.spyOn(ssh, 'connectRemote')

    await nav.openTerminalAt('remote', '/srv')

    expect(err).toHaveBeenCalled()
    expect(connect).not.toHaveBeenCalled()
  })

  it('本地：新开一条落在该目录的默认 shell 终端，并收回导航页', async () => {
    const { ssh, nav } = mount()
    const create = vi.spyOn(ssh, 'createLocalTerminal').mockResolvedValue('local-1')
    vi.spyOn(ssh, 'cdRemote')

    await nav.openTerminalAt('local', 'D:\\workspace\\repo')

    expect(create).toHaveBeenCalledWith(DEFAULT_LOCAL_SHELL, 'D:\\workspace\\repo')
    expect(nav.terminalVisible.value).toBe(true)
    expect(nav.activeNavPage.value).toBe('home')
  })

  it('空路径不动任何会话', async () => {
    const { ssh, nav } = mount()
    const cd = vi.spyOn(ssh, 'cdRemote')
    const create = vi.spyOn(ssh, 'createLocalTerminal')

    await nav.openTerminalAt('remote', '   ')
    await nav.openTerminalAt('local', '')

    expect(cd).not.toHaveBeenCalled()
    expect(create).not.toHaveBeenCalled()
  })
})
