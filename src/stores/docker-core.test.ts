/**
 * docker-core 命令构造 / 镜像传输 / 错误归类测试（2026-12-02 随生产拆分重排）
 * fixture 里的字段分隔用真实制表符（docker --format 的 printf 输出的正是 \t）
 */
import { describe, expect, it } from 'vitest'
import { shSingleQuote } from '../../shared/sh-quote-core'
import {
  dockerErrorFromResult, describeThrownDockerError,
  containerInspectCmd, containerStatsCmd, pullCmd, imagePruneCmd, imagePruneAllCmd,
  dockerSaveCmd, dockerLoadCmd, saveTempPath, suggestTarName, validateSaveName, ensureTarSuffix,
  validateRemoteDir, joinRemotePath,
  countPrunedLines,
} from './docker-core'


describe('shSingleQuote shell 引用', () => {
  it('包单引号', () => {
    expect(shSingleQuote('nginx')).toBe("'nginx'")
  })
  it("内部单引号用 '\\'' 脱出", () => {
    expect(shSingleQuote("a'b")).toBe(`'a'\\''b'`)
  })
})


describe('dockerErrorFromResult', () => {
  it('退出码 0 → null（成功，即便 stderr 有提示）', () => {
    expect(dockerErrorFromResult('Some warning on stderr', 0)).toBeNull()
  })
  it('127 / command not found → DOCKER_NOT_FOUND 且不可重试', () => {
    const d = dockerErrorFromResult('bash: docker: command not found', 127)
    expect(d?.code).toBe('DOCKER_NOT_FOUND')
    expect(d?.retryable).toBe(false)
  })
  it('permission denied 连 socket → DOCKER_PERM', () => {
    const d = dockerErrorFromResult('permission denied while trying to connect to the Docker daemon socket', 1)
    expect(d?.code).toBe('DOCKER_PERM')
  })
  it('Cannot connect to the Docker daemon → DOCKER_PERM', () => {
    expect(dockerErrorFromResult('Cannot connect to the Docker daemon at unix:///var/run/docker.sock', 1)?.code).toBe('DOCKER_PERM')
  })
  it('No such container → 目标不存在、可重试', () => {
    const d = dockerErrorFromResult('Error response from daemon: No such container: foo', 1)
    expect(d?.code).toBe('DOCKER_NOT_FOUND_OBJ')
    expect(d?.retryable).toBe(true)
  })
  it('其它非零退出 → DOCKER_EXEC_FAILED 透首行', () => {
    const d = dockerErrorFromResult('Error: something\nsecond line', 1)
    expect(d?.code).toBe('DOCKER_EXEC_FAILED')
    expect(d?.message).toBe('Error: something')
  })
  it('exit-status 缺失（null）且有 stderr → DOCKER_UNKNOWN', () => {
    expect(dockerErrorFromResult('boom', null)?.code).toBe('DOCKER_UNKNOWN')
  })
  it('docker logs（2>&1）：stderr 空但合并 stdout 含错 → 正确归类不降级', () => {
    const d = dockerErrorFromResult('', 1, 'Error response from daemon: No such container: foo')
    expect(d?.code).toBe('DOCKER_NOT_FOUND_OBJ')
    expect(d?.retryable).toBe(true)
    const p = dockerErrorFromResult('', 1, 'Cannot connect to the Docker daemon at unix:///var/run/docker.sock')
    expect(p?.code).toBe('DOCKER_PERM')
  })
  it('stderr 优先于合并 stdout（两者都有时取 stderr）', () => {
    expect(dockerErrorFromResult('permission denied while trying to connect to the Docker daemon socket', 1, 'irrelevant log')?.code).toBe('DOCKER_PERM')
  })
  it('用户看到的措辞说人话：不夹 sshd / shell 命令 / daemon 原文', () => {
    const cases: Array<[string, number, string, string]> = [
      ['bash: docker: command not found', 127, 'DOCKER_NOT_FOUND', '未检测到 Docker'],
      ['permission denied while trying to connect to the Docker daemon socket', 1, 'DOCKER_PERM', '无权访问 Docker'],
      ['Error response from daemon: No such container: foo', 1, 'DOCKER_NOT_FOUND_OBJ', '这个资源已经不在了'],
      ['Error response from daemon: volume is in use - foo', 1, 'DOCKER_IN_USE', '资源仍被容器使用'],
    ]
    for (const [stderr, exitCode, code, message] of cases) {
      const d = dockerErrorFromResult(stderr, exitCode)
      expect(d?.code).toBe(code)
      expect(d?.message).toBe(message)
      expect(`${d?.message} ${d?.hint ?? ''}`).not.toMatch(/sshd|usermod|unix:\/\/|Error response|daemon:/i)
    }
  })
})


describe('describeThrownDockerError', () => {
  it('普通 Error → EXEC_THROWN 带消息', () => {
    const d = describeThrownDockerError(new Error('channel closed'))
    expect(d.code).toBe('EXEC_THROWN')
    expect(d.message).toBe('channel closed')
  })
})

describe('容器 inspect / stats 命令', () => {
  it('容器名一律 shell 引用', () => {
    expect(containerInspectCmd('my web')).toBe(`docker container inspect 'my web'`)
    expect(containerStatsCmd("a'b")).toBe(`docker stats --no-stream --format '{{json .}}' 'a'\\''b'`)
  })
})


describe('镜像拉取 / 悬空清理', () => {
  it('pull 用 --quiet，引用按单引号转义', () => {
    expect(pullCmd('nginx:1.27')).toBe(`docker pull --quiet 'nginx:1.27'`)
  })
  it('悬空镜像清理只清 dangling（不带 -a）', () => {
    expect(imagePruneCmd()).toBe('docker image prune -f')
  })
  it('未使用镜像清理带 -a', () => {
    expect(imagePruneAllCmd()).toBe('docker image prune -a -f')
  })
  it('image prune 的 Deleted Images 表头不计入个数', () => {
    const out = 'Deleted Images:\ndeleted: sha256:aaa\ndeleted: sha256:bbb\n\nTotal reclaimed space: 1.2GB\n'
    expect(countPrunedLines(out)).toBe(2)
  })
})


describe('镜像拉取错误归类', () => {
  it('unauthorized / denied → DOCKER_AUTH，不可重试，提示 docker login', () => {
    const d = dockerErrorFromResult('Error response from daemon: unauthorized: authentication required', 1)
    expect(d?.code).toBe('DOCKER_AUTH')
    expect(d?.retryable).toBe(false)
    expect(d?.hint).toContain('docker login')
    expect(dockerErrorFromResult('denied: requested access to the resource is denied', 1)?.code).toBe('DOCKER_AUTH')
  })
  it('toomanyrequests → DOCKER_RATE_LIMIT，可重试', () => {
    const d = dockerErrorFromResult('toomanyrequests: You have reached your pull rate limit', 1)
    expect(d?.code).toBe('DOCKER_RATE_LIMIT')
    expect(d?.retryable).toBe(true)
  })
  it('permission denied 仍归 DOCKER_PERM，不被鉴权分支抢走', () => {
    expect(
      dockerErrorFromResult('permission denied while trying to connect to the Docker daemon socket', 1)?.code,
    ).toBe('DOCKER_PERM')
  })
})

describe('镜像导出 / 加载命令（纯远端）', () => {
  it('save / load 路径与引用都过单引号转义', () => {
    expect(dockerSaveCmd('nginx:1.27', '/tmp/a.tar')).toBe(`docker save -o '/tmp/a.tar' 'nginx:1.27'`)
    expect(dockerLoadCmd('/tmp/a.tar')).toBe(`docker load -i '/tmp/a.tar'`)
  })
  it('gz 先落同目录临时文件再压：退出码能反映 docker save，失败也不碰旧备份', () => {
    expect(dockerSaveCmd('nginx:1.27', '/tmp/a.tar.gz', true)).toBe(
      `docker save -o '/tmp/.a.tar.gz.part' 'nginx:1.27' && gzip -1 -c '/tmp/.a.tar.gz.part' > '/tmp/a.tar.gz'; rc=$?; rm -f '/tmp/.a.tar.gz.part'; exit $rc`,
    )
  })
  it('不压缩时不给 save 加任何管道，退出码直取 docker', () => {
    expect(dockerSaveCmd('nginx', '/tmp/a.tar', false)).toBe(`docker save -o '/tmp/a.tar' 'nginx'`)
    expect(dockerSaveCmd('nginx', '/tmp/a.tar')).not.toContain('gzip')
  })
  it('路径里的单引号被脱出，不会把命令截断', () => {
    expect(dockerSaveCmd('nginx', "/tmp/it's.tar")).toBe(`docker save -o '/tmp/it'\\''s.tar' 'nginx'`)
  })
  it('带空格的路径整体包住', () => {
    expect(dockerLoadCmd('/var/lib/my images/a.tar')).toBe(`docker load -i '/var/lib/my images/a.tar'`)
  })
})

describe('saveTempPath', () => {
  it('与目标同目录的点前缀临时文件（/tmp 常是 tmpfs，多 GB 镜像放不下）', () => {
    expect(saveTempPath('/data/img/a.tar.gz')).toBe('/data/img/.a.tar.gz.part')
    expect(saveTempPath('/a.tar.gz')).toBe('/.a.tar.gz.part')
    expect(saveTempPath('a.tar.gz')).toBe('.a.tar.gz.part')
  })
})

describe('suggestTarName', () => {
  it('去掉 namespace，只留仓库末段 + 标签', () => {
    expect(suggestTarName('harbor.ckun.io/app', 'v3.8.2')).toBe('app_v3.8.2.tar')
    expect(suggestTarName('nginx', '1.27-alpine')).toBe('nginx_1.27-alpine.tar')
    expect(suggestTarName('a/b/c/deep', 'v1')).toBe('deep_v1.tar')
  })
  it('标签里的 + 换成 _（文件系统不欢迎）', () => {
    expect(suggestTarName('app', 'v1.0+build.7')).toBe('app_v1.0_build.7.tar')
  })
  it('悬空镜像（repo 或 tag 为 <none>）用短 ID', () => {
    expect(suggestTarName('<none>', '<none>', '9f8e7d6c5b4a')).toBe('9f8e7d6c5b4a.tar')
    expect(suggestTarName('nginx', '<none>', '9f8e7d6c5b4a')).toBe('9f8e7d6c5b4a.tar')
  })
  it('既无 repo 也无 id 时给一个可用的兼底名，不产出空文件名', () => {
    expect(suggestTarName('', '')).toBe('image.tar')
  })
  it('gz 只换后缀，其余部分不变', () => {
    expect(suggestTarName('harbor.ckun.io/app', 'v3.8.2', '', true)).toBe('app_v3.8.2.tar.gz')
    expect(suggestTarName('<none>', '<none>', '9f8e7d6c5b4a', true)).toBe('9f8e7d6c5b4a.tar.gz')
  })
})

describe('validateSaveName', () => {
  it('合法名放行', () => {
    expect(validateSaveName('app_v3.8.2.tar')).toBeNull()
    expect(validateSaveName('a b.tar')).toBeNull()
  })
  it('拒绝路径分隔符 / .. / 前导 - / 控制字符 / 过长', () => {
    expect(validateSaveName('a/b.tar')).toContain('/')
    expect(validateSaveName('a..b.tar')).toContain('..')
    expect(validateSaveName('-rf.tar')).toContain('-')
    expect(validateSaveName('a\u0000b.tar')).toContain('控制字符')
    expect(validateSaveName('a'.repeat(201))).toContain('过长')
    expect(validateSaveName('   ')).toContain('不能为空')
  })
  it('归档后缀不参与校验：格式由开关决定，名字带 .gz 不再是错', () => {
    expect(validateSaveName('app.tar.gz')).toBeNull()
    expect(validateSaveName('app.tgz')).toBeNull()
    expect(validateSaveName('app.gz')).toBeNull()
  })
  it('只剩后缀的名字等于空名', () => {
    expect(validateSaveName('.tar')).toContain('不能为空')
    expect(validateSaveName('..')).toContain('不能为空')
  })
})

describe('ensureTarSuffix', () => {
  it('缺 .tar 时补上，已带不重复', () => {
    expect(ensureTarSuffix('app_v1')).toBe('app_v1.tar')
    expect(ensureTarSuffix('app_v1.tar')).toBe('app_v1.tar')
    expect(ensureTarSuffix('APP.TAR')).toBe('APP.tar')
  })
  it('按选中的格式归一：.tgz / .gz 不会被叠成 .gz.tar 这种四不像', () => {
    expect(ensureTarSuffix('app_v1.tar', true)).toBe('app_v1.tar.gz')
    expect(ensureTarSuffix('app_v1.tar.gz', true)).toBe('app_v1.tar.gz')
    expect(ensureTarSuffix('app_v1.tar.gz', false)).toBe('app_v1.tar')
    expect(ensureTarSuffix('app_v1.tgz', true)).toBe('app_v1.tar.gz')
    expect(ensureTarSuffix('app_v1.gz')).toBe('app_v1.tar')
    expect(ensureTarSuffix('app_v1.gz.tar')).toBe('app_v1.gz.tar')
  })
  it('空串原样返回（不造出 .tar 这种隐形文件名）', () => {
    expect(ensureTarSuffix('')).toBe('')
    expect(ensureTarSuffix('  ')).toBe('')
  })
  it('尾点先削掉：backup. 不能拼成 backup..tar（校验器明令禁止 ..）', () => {
    expect(ensureTarSuffix('backup.')).toBe('backup.tar')
    expect(ensureTarSuffix('backup.', true)).toBe('backup.tar.gz')
    expect(validateSaveName(ensureTarSuffix('backup.'))).toBeNull()
  })
})

describe('validateRemoteDir / joinRemotePath', () => {
  it('目录必须是绝对路径', () => {
    expect(validateRemoteDir('/tmp')).toBeNull()
    expect(validateRemoteDir('tmp')).toContain('绝对路径')
    expect(validateRemoteDir('')).toContain('不能为空')
    expect(validateRemoteDir('/tmp\u0000x')).toContain('控制字符')
  })
  it('拼路径去重尾斜杠，根目录不多加一道', () => {
    expect(joinRemotePath('/tmp', 'a.tar')).toBe('/tmp/a.tar')
    expect(joinRemotePath('/tmp/', 'a.tar')).toBe('/tmp/a.tar')
    expect(joinRemotePath('/tmp///', 'a.tar')).toBe('/tmp/a.tar')
    expect(joinRemotePath('/', 'a.tar')).toBe('/a.tar')
  })
  it('文件名为空时只回收目录本身（不产出以 / 结尾的半截路径）', () => {
    expect(joinRemotePath('/tmp/', '')).toBe('/tmp')
    expect(joinRemotePath('/', ' ')).toBe('/')
  })
})
