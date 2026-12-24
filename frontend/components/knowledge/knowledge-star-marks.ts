import type { Vec3 } from '@/utils/knowledge-star-core'

/** 布局的静态部分：分子落点与样式档位，自转/公转与投影每帧另算 */
export interface NodeBase {
  id: string
  /** 所属分子（簇）键 */
  clusterKey: string
  /** 簇内局部单位点（簇心原子为原点） */
  u: Vec3
  /** 权重半径（未乘深度系数与显示系数） */
  r: number
  label: string
  cls: string
  /** 关键节点（簇心 / 选中 / 邻居 / hover）的标签垫一枚描边胶囊 */
  pill: boolean
}

export interface NodeMark {
  id: string
  x: number
  y: number
  /** 深度（大 = 远）：画家算法按它降序绘制 */
  depth: number
  r: number
  label: string
  cls: string
  pill: boolean
  pillW: number
  pillH: number
  labelY: number
}

export interface EdgeMark {
  id: string
  x1: number
  y1: number
  x2: number
  y2: number
  w: number
  cls: string
  /** 中点与文字标签：共现/提及画在线上，语义关系留空 */
  mx: number
  my: number
  label: string
  /** 原生 tooltip：标签只能写「共现 n」/「提及」，具体是谁放这里 */
  tip: string
}

export interface DragState {
  /** 拖拽起点的节点 id（空白处为空串）：有 id = 拖单个原子（跟手平移），无 = 整体旋转 */
  id: string
  startX: number
  startY: number
  lastX: number
  lastY: number
  moved: boolean
  /** 角速度平滑值（rad/s，仅场景拖拽用）：松手后按它做惯性 */
  vx: number
  vy: number
  /** 上一帧 pointermove 时间戳（ms）：算角速度用 */
  lastT: number
  /** 指针 id 与捕获它的元素：pointerup 一定回到这里，松手时释放捕获 */
  pid: number
  target: Element | null
}
