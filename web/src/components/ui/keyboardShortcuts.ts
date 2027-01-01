export interface ShortcutItem {
  keys: string[];
  description: string;
}

export interface ShortcutGroup {
  title: string;
  items: ShortcutItem[];
}

export const SHORTCUT_GROUPS: ShortcutGroup[] = [
  {
    title: "全局导航",
    items: [
      { keys: ["Ctrl / ⌘", "K"], description: "打开 / 关闭命令面板" },
      { keys: ["?"], description: "打开 / 关闭快捷键一览" },
      { keys: ["Esc"], description: "关闭当前弹窗或菜单" },
    ],
  },
  {
    title: "命令面板",
    items: [
      { keys: ["↑", "↓"], description: "在结果项之间上下移动" },
      { keys: ["Enter"], description: "跳转或执行当前选中项" },
      { keys: ["Esc"], description: "关闭命令面板" },
    ],
  },
  {
    title: "工作台与会话",
    items: [
      { keys: ["Enter"], description: "确认重命名 / 发送单行提示" },
      { keys: ["Shift", "Enter"], description: "在输入框中换行" },
      { keys: ["Ctrl / ⌘", "Enter"], description: "快捷发送当前消息" },
      { keys: ["Esc"], description: "取消编辑或关闭侧边浮层" },
    ],
  },
];

interface EditableLike {
  tagName?: string;
  isContentEditable?: boolean;
  getAttribute?: (name: string) => string | null;
}

export function isEditableEventTarget(target: unknown): boolean {
  if (!target || typeof target !== "object") return false;
  const el = target as EditableLike;
  const tag = typeof el.tagName === "string" ? el.tagName.toUpperCase() : "";
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") {
    return true;
  }
  if (el.isContentEditable === true) {
    return true;
  }
  const attr =
    typeof el.getAttribute === "function" ? el.getAttribute("contenteditable") : null;
  if (attr !== null && attr !== undefined && attr.toLowerCase() !== "false") {
    return attr === "" || attr.toLowerCase() === "true" || attr.toLowerCase() === "plaintext-only";
  }
  return false;
}

export function shouldOpenShortcutsModal(e: {
  key: string;
  ctrlKey?: boolean;
  metaKey?: boolean;
  altKey?: boolean;
  target: unknown;
}): boolean {
  if (e.key !== "?") return false;
  if (e.ctrlKey || e.metaKey || e.altKey) return false;
  return !isEditableEventTarget(e.target);
}
