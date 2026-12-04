/**
 * #1785 MCP 导入待补配路径展示格式化。
 *
 * 后端已把 `import_config_paths` 与安全审计清单（`redacted_fields`，
 * 含工具 schema 样例清理产生的 `/tools/*` 路径）分离；此处对后端下发的
 * 路径做防御性处理：去重、剔除 `/tools/` 前缀的审计路径，避免存量/异常
 * 数据把无关路径展示给用户。
 */

/**
 * 待补配路径字符串（逗号分隔）→ 展示文本（换行分隔）。
 *
 * - 重复路径只保留一次（保序）
 * - 剔除空串与 `/tools/` 前缀的工具 schema 审计路径
 * - 过滤后无内容时返回空串（模板据此只保留确认勾选框）
 */
export function formatImportConfigPaths(paths: string | null | undefined): string {
  if (!paths) {
    return '';
  }
  return Array.from(
    new Set(
      paths
        .split(',')
        .map(path => path.trim())
        .filter(path => path && !path.startsWith('/tools/')),
    ),
  ).join('\n');
}
