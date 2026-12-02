/**
 * Skill 详情页 markdown 相对/绝对链接跳转（纯函数，无框架依赖）。
 *
 * 多根目录包（如 assets/ + my-skill/）中，链接从当前文件目录起算，允许 ../ 越过当前根
 * 到达兄弟根；绝对路径（以 / 开头）先按制品包根查找，找不到时再按当前文件所属根回退，
 * 以保持单文件夹包 `/SKILL.md` 的原行为。
 */

/** 文件树节点的最小结构约束（与 CustomTreeNode 结构兼容） */
export interface SkillJumpNodeLike {
  label: string;
  path?: string;
  children?: SkillJumpNodeLike[];
}

/** 将当前文件路径与目标链接解析为从制品包根起的路径段 */
export function resolveSkillJumpSegments(currentFilePath: string, targetPath: string): string[] {
  const normalizedCurrent = currentFilePath.replace(/\\/g, '/');
  const normalizedTarget = targetPath.replace(/\\/g, '/');
  let segments: string[];
  if (normalizedTarget.startsWith('/')) {
    segments = [];
  } else {
    segments = normalizedCurrent.split('/').filter(Boolean);
    segments.pop();
  }
  for (const part of normalizedTarget.split('/').filter(Boolean)) {
    if (part === '..') {
      segments.pop();
    } else if (part !== '.') {
      segments.push(part);
    }
  }
  return segments;
}

function findNodeBySegments<T extends SkillJumpNodeLike>(level: T[] | undefined, segments: string[]): T | null {
  if (!level || segments.length === 0) {
    return null;
  }
  let curr: T | undefined;
  let nodes: T[] | undefined = level;
  for (const label of segments) {
    if (!nodes) {
      return null;
    }
    curr = nodes.find((node) => node.label === label);
    if (!curr) {
      return null;
    }
    nodes = curr.children as T[] | undefined;
  }
  return curr ?? null;
}

function findOwnerRoot<T extends SkillJumpNodeLike>(roots: T[], currentFilePath: string): T | undefined {
  return (
    roots.find((node) => {
      const nodePath = node.path || node.label;
      return currentFilePath === nodePath || currentFilePath.startsWith(`${nodePath}/`);
    }) ?? roots[0]
  );
}

/**
 * 在所属根目录上下文中解析链接（与历史 findNodeByContext 一致）：
 * 绝对路径从该根的子节点起算；若第一段等于根 label 则去掉后再查找。
 */
function findNodeByOwnerContext<T extends SkillJumpNodeLike>(
  ownerRoot: T,
  currentFilePath: string,
  targetPath: string
): T | null {
  let segments = currentFilePath.replace(/\\/g, '/').split('/').filter(Boolean);
  segments.pop();
  if (targetPath.startsWith('/')) {
    segments = [];
  }
  for (const part of targetPath.replace(/\\/g, '/').split('/').filter(Boolean)) {
    if (part === '..') {
      segments.pop();
    } else if (part !== '.') {
      segments.push(part);
    }
  }
  if (segments.length > 0 && segments[0] === ownerRoot.label) {
    segments.shift();
  }
  if (segments.length === 0) {
    return ownerRoot;
  }
  return findNodeBySegments(ownerRoot.children as T[] | undefined, segments);
}

/**
 * 在多根文件树中定位 markdown 链接目标。
 *
 * @returns 目标节点；路径越界或不存在时返回 null
 */
export function findSkillFileByJump<T extends SkillJumpNodeLike>(
  roots: T[],
  currentFilePath: string,
  targetPath: string
): T | null {
  if (!roots?.length || !currentFilePath || !targetPath) {
    return null;
  }

  const fromForest = findNodeBySegments(roots, resolveSkillJumpSegments(currentFilePath, targetPath));
  if (fromForest) {
    return fromForest;
  }

  const ownerRoot = findOwnerRoot(roots, currentFilePath);
  if (!ownerRoot) {
    return null;
  }
  return findNodeByOwnerContext(ownerRoot, currentFilePath, targetPath);
}
