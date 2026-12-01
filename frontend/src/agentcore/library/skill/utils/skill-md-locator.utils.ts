/**
 * Skill 制品包中 SKILL.md 的定位规则（纯函数，无框架依赖，便于单测）。
 *
 * 与后端 ZipValidationUtils.validateDirectoryStructure 的递归定位规则一致：
 * 1. 优先根级 SKILL.md：根级带 frontmatter 时，子目录不能再出现带 frontmatter 的 SKILL.md（歧义）；
 *    根级不带 frontmatter 而子目录有带 frontmatter 的 → 根级视为普通文档，回落到子目录定位；
 * 2. 否则取带 frontmatter 的、路径最浅的唯一 SKILL.md；最浅层有多份 → 歧义。
 *    若全部不带 frontmatter，则在全部候选中按同样规则选取（用于提示"name/description 为空"，而不是结构异常）；
 * 3. macOS 打包元数据（__MACOSX/、.DS_Store、._*）不参与定位。
 *
 * 不再限制目录层级、根级额外文件/目录数量，也不比对目录名与 name 是否一致。
 */

export const SKILL_MD_FILE_NAME = 'SKILL.md';

const MACOSX_RESOURCE_FORK_DIR = '__MACOSX';

const MACOSX_APPLE_DOUBLE_PREFIX = '._';

const MACOSX_FINDER_INFO_FILE = '.DS_STORE';

/** 文件树节点的最小结构约束（与 CustomTreeNode 结构兼容） */
export interface SkillTreeNodeLike {
  label: string;
  isDir?: boolean;
  children?: SkillTreeNodeLike[];
}

/** 文件树中定位到的 SKILL.md：node 为文件节点，ancestors 为从树根到该文件的目录节点（由外到内） */
export interface SkillMdLocation<T> {
  node: T;
  ancestors: T[];
}

/**
 * 是否为 SKILL.md 条目（文件名大小写不敏感），形如 `SKILL.md`、`my-skill/SKILL.md`、`a/b/SKILL.md`
 */
export function isSkillMdPath(path: string): boolean {
  const lower = path.replace(/\\/g, '/').toLowerCase();
  return lower === SKILL_MD_FILE_NAME.toLowerCase() || lower.endsWith(`/${SKILL_MD_FILE_NAME.toLowerCase()}`);
}

/**
 * 是否为 macOS 打包元数据：__MACOSX/ 资源分叉目录、._xxx AppleDouble 文件、.DS_Store（均大小写不敏感）
 */
export function isMacOsMetadata(path: string): boolean {
  const segments = path.replace(/\\/g, '/').split('/');
  return (
    segments[0]?.toUpperCase() === MACOSX_RESOURCE_FORK_DIR ||
    segments.some(
      (segment) =>
        segment.startsWith(MACOSX_APPLE_DOUBLE_PREFIX) ||
        segment.toUpperCase() === MACOSX_FINDER_INFO_FILE
    )
  );
}

/** 路径段数：根级文件为 1，`a/SKILL.md` 为 2 */
function depthOf(path: string): number {
  return path.split('/').filter(Boolean).length;
}

/**
 * 在 zip 条目路径列表中定位 SKILL.md（导入弹窗预校验使用）。
 *
 * @param paths 归一化后的条目路径（反斜杠已转为 /，末尾 / 已去除）
 * @param hasFrontmatter 判断指定路径的 SKILL.md 是否带有效 frontmatter（name/description 非空）
 * @returns 定位到的 SKILL.md 路径；未找到任何 SKILL.md 或存在歧义时返回 null
 */
export function locateSkillMdEntry(paths: string[], hasFrontmatter: (path: string) => boolean): string | null {
  // 候选按（深度, 路径）升序：根级最前，同层按字典序稳定排序
  const candidates = paths
    .filter((path) => !isMacOsMetadata(path) && isSkillMdPath(path))
    .sort((a, b) => depthOf(a) - depthOf(b) || a.localeCompare(b));
  if (candidates.length === 0) {
    return null;
  }

  const frontmatterOnly = (list: string[]) => list.filter((path) => hasFrontmatter(path));

  // 情况1：根级 SKILL.md 优先（平铺结构）
  const shallowestCandidate = candidates[0] ?? '';
  const root = depthOf(shallowestCandidate) === 1 ? shallowestCandidate : null;
  if (root) {
    const childWithFrontmatter = frontmatterOnly(candidates.slice(1));
    if (hasFrontmatter(root)) {
      // 根级带 frontmatter：子目录不能再出现带 frontmatter 的 SKILL.md，否则无法确定 skill 入口
      return childWithFrontmatter.length > 0 ? null : root;
    }
    if (childWithFrontmatter.length === 0) {
      // 根级不带 frontmatter，子目录也没有 → 仍选根级，由调用方提示 name/description 为空
      return root;
    }
    // 根级不带 frontmatter 而子目录有带 frontmatter 的 → 回落到情况2
  }

  // 情况2：递归定位——优先用带 frontmatter 的候选消歧，取路径最浅的唯一一份
  const frontmatterCandidates = frontmatterOnly(candidates);
  const pool = frontmatterCandidates.length > 0 ? frontmatterCandidates : candidates;
  const shallowestDepth = depthOf(pool[0] ?? '');
  const shallowest = pool.filter((path) => depthOf(path) === shallowestDepth);
  return shallowest.length === 1 ? (shallowest[0] ?? null) : null;
}

/**
 * 在技能详情文件树中递归查找 SKILL.md（文件名大小写不敏感）。
 *
 * 广度优先遍历：优先树根（或当前包根）下的 SKILL.md，否则取路径最浅的一份（同深度取树中顺序靠前的一份）。
 * 不再假定唯一子目录或 innerData[0] 就是 skill 目录（如 `assets/ + my-skill/SKILL.md`、`a/b/SKILL.md`）。
 *
 * @returns 定位结果（文件节点 + 祖先目录）；树中不存在 SKILL.md 时返回 undefined
 */
export function findSkillMdNode<T extends SkillTreeNodeLike>(tree: T[]): SkillMdLocation<T> | undefined {
  const queue: SkillMdLocation<T>[] = tree.map((node) => ({ node, ancestors: [] as T[] }));
  while (queue.length > 0) {
    const current = queue.shift();
    if (!current) {
      continue;
    }
    if (isSkillMdNode(current.node)) {
      return current;
    }
    const children = (current.node.children ?? []) as T[];
    for (const child of children) {
      queue.push({ node: child, ancestors: [...current.ancestors, current.node] });
    }
  }
  return undefined;
}

function isSkillMdNode(node: SkillTreeNodeLike): boolean {
  return !node.isDir && (node.label ?? '').toLowerCase() === SKILL_MD_FILE_NAME.toLowerCase();
}
