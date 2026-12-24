/**
 * 笺纸块菜单与段落手柄共用的线性图标 + 手柄徽章。
 *
 * 图标统一 stroke="currentColor" + fill="none"，自动适配主题；尺寸由容器的 .ic 决定。
 * 这批图标是 DESIGN.md「菜单项不配图标」的显式例外：格式菜单的每一项本身就是一个
 * **格式/块类型**（H1 与列表与表格扫一眼要分得清），与执行落点菜单 kind 面同源。
 */
import type { KbBlockType } from '@/utils/kb-blocks'

export const IC = {
  ul: '<svg viewBox="0 0 16 16"><path d="M6 4h8M6 8h8M6 12h8"/><circle cx="3" cy="4" r="1" fill="currentColor" stroke="none"/><circle cx="3" cy="8" r="1" fill="currentColor" stroke="none"/><circle cx="3" cy="12" r="1" fill="currentColor" stroke="none"/></svg>',
  ol: '<svg viewBox="0 0 16 16"><path d="M6 4h8M6 8h8M6 12h8"/><path d="M2.2 3.2 3 2.8V5M2 6.8c.4-.4 1.2-.3 1.4.2.2.6-.4.9-1.2 1.5.9-.1 1.4.3 1.3.9-.1.7-1 .8-1.6.4" stroke-width="0.9"/></svg>',
  todo: '<svg viewBox="0 0 16 16"><rect x="2.5" y="2.5" width="11" height="11" rx="2.5"/><path d="m5.4 8.2 1.9 1.9 3.4-3.8"/></svg>',
  quote: '<svg viewBox="0 0 16 16"><path d="M4 4v8M8 5.5A1.5 1.5 0 0 1 9.5 4H12v4H9.5A1.5 1.5 0 0 1 8 6.5z"/></svg>',
  mark: '<svg viewBox="0 0 16 16"><path d="m8.6 3.2 4.2 4.2-5.4 5.4H3.2V8.6z"/><path d="M2.5 14.5h11"/></svg>',
  indent: '<svg viewBox="0 0 16 16"><path d="M3 6.5 5 8.5 3 10.5"/><path d="M7 4h7M7 8h7M7 12h7"/></svg>',
  color: '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="5.5"/><circle cx="6" cy="6.6" r="0.8" fill="currentColor" stroke="none"/><circle cx="10" cy="6.6" r="0.8" fill="currentColor" stroke="none"/><circle cx="8" cy="10.4" r="1.4"/></svg>',
  ai: '<svg viewBox="0 0 16 16"><path d="M8 2.5 9.3 6 13 7.3 9.3 8.6 8 12.1 6.7 8.6 3 7.3 6.7 6z"/><path d="M12.4 11.2l.6 1.6 1.6.6-1.6.6-.6 1.6-.6-1.6-1.6-.6 1.6-.6z" stroke-width="1"/></svg>',
  copy: '<svg viewBox="0 0 16 16"><rect x="5.5" y="5.5" width="8" height="8" rx="1.5"/><path d="M10.5 5.5v-2a1 1 0 0 0-1-1h-6a1 1 0 0 0-1 1v6a1 1 0 0 0 1 1h2"/></svg>',
  cut: '<svg viewBox="0 0 16 16"><circle cx="4.5" cy="12" r="1.8"/><circle cx="11.5" cy="12" r="1.8"/><path d="M5.8 10.6 11 3M10.2 10.6 5 3"/></svg>',
  trash: '<svg viewBox="0 0 16 16"><path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5 5.2 13h5.6l.7-8.5"/><path d="M6.8 7v4M9.2 7v4"/></svg>',
  add: '<svg viewBox="0 0 16 16"><rect x="2.5" y="2.5" width="11" height="11" rx="2.5"/><path d="M8 5.5v5M5.5 8h5"/></svg>',
  para: '<svg viewBox="0 0 16 16"><path d="M4 3.5h8M4 6.5h8M4 9.5h5"/></svg>',
  chev: '<svg viewBox="0 0 16 16"><path d="M6 4l4 4-4 4"/></svg>',
  check: '<svg viewBox="0 0 16 16"><path d="m3.5 8.5 3 3 6-6.5"/></svg>',
  alignL: '<svg viewBox="0 0 16 16"><path d="M2.5 4h11M2.5 8h7M2.5 12h11"/></svg>',
  alignC: '<svg viewBox="0 0 16 16"><path d="M2.5 4h11M4.5 8h7M2.5 12h11"/></svg>',
  alignR: '<svg viewBox="0 0 16 16"><path d="M2.5 4h11M6.5 8h7M2.5 12h11"/></svg>',
  more: '<svg viewBox="0 0 16 16"><path d="M3 4h10M5.5 8H13M5.5 12H13M3 6.5 4.5 8 3 9.5"/></svg>',
  less: '<svg viewBox="0 0 16 16"><path d="M3 4h10M7 8h6M7 12h6M4.5 6.5 3 8l1.5 1.5"/></svg>',
  table: '<svg viewBox="0 0 16 16"><rect x="2.5" y="3" width="11" height="10" rx="1.5"/><path d="M2.5 6.5h11M6.5 6.5v6.5"/></svg>',
  date: '<svg viewBox="0 0 16 16"><rect x="2.5" y="3.5" width="11" height="10" rx="1.5"/><path d="M2.5 6.5h11M5.5 2v2.5M10.5 2v2.5"/></svg>',
  file: '<svg viewBox="0 0 16 16"><path d="M8.5 4.5 5 8a2.1 2.1 0 0 0 3 3l4-4a3.3 3.3 0 0 0-4.7-4.7L3.6 6a4.6 4.6 0 0 0 6.5 6.5l3.4-3.4"/></svg>',
  emoji: '<svg viewBox="0 0 16 16"><circle cx="8" cy="8" r="5.5"/><path d="M6 9.5a2.6 2.6 0 0 0 4 0"/><circle cx="6" cy="6.5" r="0.7" fill="currentColor" stroke="none"/><circle cx="10" cy="6.5" r="0.7" fill="currentColor" stroke="none"/></svg>',
  link: '<svg viewBox="0 0 16 16"><path d="M6.5 9.5 9.5 6.5"/><path d="M7.5 4.5 9 3a2.5 2.5 0 0 1 3.5 3.5L11 8"/><path d="M8.5 11.5 7 13a2.5 2.5 0 0 1-3.5-3.5L5 8"/></svg>',
  linkExt: '<svg viewBox="0 0 16 16"><path d="M7 4H4a1 1 0 0 0-1 1v7a1 1 0 0 0 1 1h7a1 1 0 0 0 1-1V9"/><path d="M9.5 2.5H13.5V6.5"/><path d="M13 3 8.5 7.5"/></svg>',
  math: '<svg viewBox="0 0 16 16"><path d="M3.5 3.5h9l-5 4.5 5 4.5h-9"/><path d="M12.5 3.5v9" stroke-width="0.9"/></svg>',
  hr: '<svg viewBox="0 0 16 16"><path d="M2.5 8h11"/></svg>',
}

export interface KbBadgeSpec {
  kind: 'text' | 'icon'
  value: string
}

/** 手柄徽章：文字类块给字（参考稿的 T / H1 / H2 / H3 / {}），其余给线性图标 */
export function handleBadge(type: KbBlockType): KbBadgeSpec {
  switch (type) {
    case 'p': return { kind: 'text', value: 'T' }
    case 'h1': return { kind: 'text', value: 'H1' }
    case 'h2': return { kind: 'text', value: 'H2' }
    case 'h3': return { kind: 'text', value: 'H3' }
    case 'code': return { kind: 'text', value: '{}' }
    case 'math': return { kind: 'text', value: '∑' }
    case 'hr': return { kind: 'text', value: '—' }
    case 'ul': return { kind: 'icon', value: IC.ul }
    case 'ol': return { kind: 'icon', value: IC.ol }
    case 'todo': return { kind: 'icon', value: IC.todo }
    case 'quote': return { kind: 'icon', value: IC.quote }
    case 'table': return { kind: 'icon', value: IC.table }
    case 'date': return { kind: 'icon', value: IC.date }
    case 'file': return { kind: 'icon', value: IC.file }
    case 'link': return { kind: 'icon', value: IC.link }
  }
}

/** 「在下方添加 ▸ 表情」面板的候选。常用表情，点到即插入 */
export const KB_EMOJIS: readonly string[] = [
  '😀', '😂', '🥰', '😭', '🤔', '😅',
  '👍', '🙏', '👏', '💪', '🎉', '🔥',
  '✅', '❌', '⭐', '💡', '📌', '🚀',
  '📎', '📅', '⚠️', '❤️', '🧠', '🔖',
]
