/**
 * config-tools 纯函数工具（不依赖 Angular，便于 karma 单测直接 import）。
 */

/** 待保存插件条目的版本相关字段子集。 */
export interface ToolVersionSource {
  /** 已有引用：版本字符串或 null（null=跟随最新）；新增插件不带该属性（undefined）。 */
  resource_version?: string | null;
  /** 新增插件的锚定版本（添加弹窗已锚定广场 plaza_version_id，#1735）。 */
  last_version_id?: string | null;
}

/**
 * 计算插件保存时的 tool_version（#1735）：
 * 新添加的插件不带 resource_version 属性（undefined），取 last_version_id；
 * 已有引用的 resource_version 为版本字符串或 null（null=跟随最新），原样保留，
 * 不被规范化为固定版本。
 */
export function resolveToolVersionForSave(item: ToolVersionSource): string | null | undefined {
  return item.resource_version !== undefined ? item.resource_version : item.last_version_id;
}
