/**
 * 按角色各调一次再合并 —— 知识图谱读接口的可见性是「某角色能看到什么」，
 * 而前端是「所有角色的并集」（统一图不选角色）。后端裁剪在 SQL 里做，前端只做并集。
 *
 * 没有角色时以 `undefined` 调一次：后端此时只放行 global 文档。
 */

/** 按角色各调一次，返回全部成功的结果；一个都没成功才抛第一个失败原因。 */
export async function collectByRole<T>(
  roleIds: string[],
  call: (roleId?: string) => Promise<T>,
): Promise<T[]> {
  const targets: (string | undefined)[] = roleIds.length ? roleIds : [undefined]
  const settled = await Promise.allSettled(targets.map(call))
  const ok = settled.flatMap(s => (s.status === 'fulfilled' ? [s.value] : []))
  if (!ok.length) throw (settled[0] as PromiseRejectedResult).reason
  return ok
}

/** 多份结果按键去重合并（先到先得）；键由调用方给（行不一定都有 id）。 */
export function unionByKey<T>(groups: T[][], key: (item: T) => string): T[] {
  const seen = new Set<string>()
  const out: T[] = []
  for (const group of groups) {
    for (const item of group) {
      const k = key(item)
      if (seen.has(k)) continue
      seen.add(k)
      out.push(item)
    }
  }
  return out
}

/** 多份结果按 id 去重合并（先到先得），用于实体 / 关系这类带 id 的行。 */
export function unionById<T extends { id: string }>(groups: T[][]): T[] {
  return unionByKey(groups, item => item.id)
}
