/**
 * sftp-download-target 单测：钉住下载落点解析、取消中止与四种传输形态的冲突目标路径。
 */
import { describe, expect, it, vi } from 'vitest'
import {
  isLocalTarget,
  resolveConflictTargetPath,
  resolveDownloadDir,
} from './sftp-download-target'

describe('resolveDownloadDir', () => {
  it('非 chooseDir 的下载：直接用 targetDir，未给时回退本地栏 cwd，不弹窗', async () => {
    const pickDir = vi.fn()
    const r1 = await resolveDownloadDir({
      isDownload: true, targetDir: 'E:\\picked', localCwd: 'D:\\home', pickDir,
    })
    expect(r1).toEqual({ dir: 'E:\\picked', explicit: false })
    const r2 = await resolveDownloadDir({
      isDownload: true, localCwd: 'D:\\home', pickDir,
    })
    expect(r2).toEqual({ dir: 'D:\\home', explicit: false })
    expect(pickDir).not.toHaveBeenCalled()
  })

  it('chooseDir 下载：以 localCwd 为默认路径弹选择器，返回用户选中的目录并标 explicit', async () => {
    const pickDir = vi.fn(async () => 'F:\\dl\\custom')
    const r = await resolveDownloadDir({
      isDownload: true, chooseDir: true, localCwd: 'D:\\home', pickDir,
    })
    expect(pickDir).toHaveBeenCalledWith('D:\\home')
    expect(r).toEqual({ dir: 'F:\\dl\\custom', explicit: true })
  })

  it('chooseDir 用户在对话框取消：返回 dir=null（调用方据此中止整批），不得回退 localCwd', async () => {
    const r = await resolveDownloadDir({
      isDownload: true, chooseDir: true, localCwd: 'D:\\home',
      pickDir: async () => null,
    })
    expect(r.dir).toBeNull()
  })

  it('上传/同侧复制（isDownload=false）：不弹选择器，透传 targetDir', async () => {
    const pickDir = vi.fn()
    const r = await resolveDownloadDir({
      isDownload: false, chooseDir: true, targetDir: '/srv/dest', localCwd: 'D:\\home', pickDir,
    })
    expect(r.dir).toBe('/srv/dest')
    expect(r.explicit).toBe(false)
    expect(pickDir).not.toHaveBeenCalled()
  })
})

describe('isLocalTarget / resolveConflictTargetPath', () => {
  const joinLocal = async (name: string, dir?: string) => `${dir ?? 'LOCAL_CWD'}\\${name}`
  const joinRemote = (name: string, dir?: string) => `${dir ?? 'REMOTE_CWD'}/${name}`

  it('四种形态的目标侧判定正确', () => {
    expect(isLocalTarget('local', false)).toBe(false) // 上传到远程
    expect(isLocalTarget('local', true)).toBe(true) // 本地同侧复制
    expect(isLocalTarget('remote', false)).toBe(true) // 下载到本地
    expect(isLocalTarget('remote', true)).toBe(false) // 远端同侧复制
  })

  it('下载到用户自选目录时：冲突检查查的是 targetDir，不是本地栏 cwd', async () => {
    const p = await resolveConflictTargetPath({
      name: 'a.log', side: 'remote', targetDir: 'E:\\chosen',
      joinLocal, joinRemote,
    })
    expect(p).toBe('E:\\chosen\\a.log')
  })

  it('上传与两种同侧复制的冲突路径落在各自目标侧目录', async () => {
    await expect(resolveConflictTargetPath({
      name: 'u.bin', side: 'local', targetDir: undefined, joinLocal, joinRemote,
    })).resolves.toBe('REMOTE_CWD/u.bin')
    await expect(resolveConflictTargetPath({
      name: 'c.bin', side: 'local', copy: true, targetDir: 'D:\\dst', joinLocal, joinRemote,
    })).resolves.toBe('D:\\dst\\c.bin')
    await expect(resolveConflictTargetPath({
      name: 'r.bin', side: 'remote', copy: true, targetDir: '/tmp/dst', joinLocal, joinRemote,
    })).resolves.toBe('/tmp/dst/r.bin')
  })
})
