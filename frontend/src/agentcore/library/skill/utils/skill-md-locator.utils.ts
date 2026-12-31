import { parse as parseYaml } from 'yaml';

/**
 * Skill 制品包中 SKILL.md 的定位规则（纯函数，无框架依赖，便于单测）。
 *
 * 导入弹窗预校验（locateSkillMdEntry：在 zip 条目路径中定位）与详情页自动打开（findSkillMdNode：在文件树中定位）
 * 共用同一套消歧规则（selectSkillMdCandidate），并与后端 ZipValidationUtils.validateDirectoryStructure 一致：
 * 1. 优先根级 SKILL.md：根级带 frontmatter 时，子目录不能再出现带 frontmatter 的 SKILL.md（歧义）；
 *    根级不带 frontmatter 而子目录有带 frontmatter 的 → 根级视为普通文档，回落到子目录定位；
 * 2. 否则取带 frontmatter 的、路径最浅的唯一 SKILL.md；最浅层有多份 → 歧义。
 *    若全部不带 frontmatter，则在全部候选中按同样规则选取（用于提示"name/description 为空"，而不是结构异常）；
 * 3. macOS 打包元数据不参与定位：任意路径段为 __MACOSX、._* 或 .DS_Store（大小写不敏感），
 *    嵌套的 `my-skill/__MACOSX/SKILL.md` 同样视为元数据。
 *
 * "带 frontmatter"的判定为解析出的 name、description 均 trim 后非空，由 parseSkillMdFrontmatter /
 * hasValidSkillMdFrontmatter 提供，导入弹窗与详情页共用同一判据。
 * 解析与后端 ZipValidationUtils.parseYamlFrontmatter 对齐：yaml 库（对应 SnakeYAML）+
 * name/description/compatibility 类型归一化为字符串；非法 YAML 回退逐行解析。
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
 * 是否为 macOS 打包元数据：任意路径段为 __MACOSX/ 资源分叉目录、._xxx AppleDouble 文件或 .DS_Store（均大小写不敏感）。
 * 与后端 ZipValidationUtils.isMacOsMetadata 一致：__MACOSX 不要求位于首段，`my-skill/__MACOSX/SKILL.md` 同样视为元数据
 */
export function isMacOsMetadata(path: string): boolean {
  return path
    .replace(/\\/g, '/')
    .split('/')
    .some(
      (segment) =>
        segment.toUpperCase() === MACOSX_RESOURCE_FORK_DIR ||
        segment.startsWith(MACOSX_APPLE_DOUBLE_PREFIX) ||
        segment.toUpperCase() === MACOSX_FINDER_INFO_FILE
    );
}

/** 路径段数：根级文件为 1，`a/SKILL.md` 为 2 */
function depthOf(path: string): number {
  return path.split('/').filter(Boolean).length;
}

/** 参与定位的 SKILL.md 候选：path 为归一化后的条目路径，value 为调用方关心的载荷（条目路径本身，或树节点的定位结果） */
interface SkillMdCandidate<V> {
  path: string;
  value: V;
}

/** 候选排序：（深度, 路径）升序——根级最前，同层按字典序稳定排序（与后端 sorted(深度, Path::toString) 一致） */
function byDepthThenPath<V>(a: SkillMdCandidate<V>, b: SkillMdCandidate<V>): number {
  return depthOf(a.path) - depthOf(b.path) || a.path.localeCompare(b.path);
}

/**
 * 候选消歧的核心规则：locateSkillMdEntry 与 findSkillMdNode 共用，保证导入预校验与详情页定位不会得出不同结论。
 *
 * @param candidates 已排除 macOS 元数据、按（深度, 路径）升序排列的候选
 * @param hasFrontmatter 判断候选是否带有效 frontmatter（name/description 非空）
 * @returns 定位到的候选；无候选或存在歧义时返回 undefined
 */
function selectSkillMdCandidate<V>(
  candidates: SkillMdCandidate<V>[],
  hasFrontmatter: (candidate: SkillMdCandidate<V>) => boolean
): SkillMdCandidate<V> | undefined {
  if (candidates.length === 0) {
    return undefined;
  }

  const frontmatterOnly = (list: SkillMdCandidate<V>[]) => list.filter((candidate) => hasFrontmatter(candidate));

  // 情况1：根级 SKILL.md 优先（平铺结构）
  const shallowestCandidate = candidates[0];
  const root = shallowestCandidate && depthOf(shallowestCandidate.path) === 1 ? shallowestCandidate : undefined;
  if (root) {
    const childWithFrontmatter = frontmatterOnly(candidates.slice(1));
    if (hasFrontmatter(root)) {
      // 根级带 frontmatter：子目录不能再出现带 frontmatter 的 SKILL.md，否则无法确定 skill 入口
      return childWithFrontmatter.length > 0 ? undefined : root;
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
  const shallowestDepth = depthOf(pool[0]?.path ?? '');
  const shallowest = pool.filter((candidate) => depthOf(candidate.path) === shallowestDepth);
  return shallowest.length === 1 ? shallowest[0] : undefined;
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
  const candidates: SkillMdCandidate<string>[] = paths
    .filter((path) => !isMacOsMetadata(path) && isSkillMdPath(path))
    .map((path) => ({ path, value: path }))
    .sort(byDepthThenPath);
  const selected = selectSkillMdCandidate(candidates, (candidate) => hasFrontmatter(candidate.path));
  return selected ? selected.value : null;
}

/**
 * 在技能详情文件树中定位 SKILL.md（文件名大小写不敏感），与 locateSkillMdEntry 完全同一套规则（共用 selectSkillMdCandidate）：
 * 根级优先并按 frontmatter 消歧，否则取路径最浅的唯一一份；存在歧义时不随便打开错误文件，返回 undefined。
 * macOS 打包元数据按"祖先 label + 自身 label"拼出的路径判定（如 `__MACOSX/SKILL.md`、`my-skill/__MACOSX/SKILL.md`、
 * `._SKILL.md`），整棵子树跳过；不再"见到第一个 SKILL.md 就返回"。
 * 不再假定唯一子目录或 innerData[0] 就是 skill 目录（如 `assets/ + my-skill/SKILL.md`、`a/b/SKILL.md`）。
 *
 * @param tree 文件树（是否已经 sortTree 排序均可：候选会重新按深度、路径排序）
 * @param hasFrontmatter 判断候选节点是否带有效 frontmatter（name/description 非空）；缺省视为全部不带 frontmatter
 * @returns 定位结果（文件节点 + 祖先目录）；树中不存在可定位的 SKILL.md 或存在歧义时返回 undefined
 */
export function findSkillMdNode<T extends SkillTreeNodeLike>(
  tree: T[],
  hasFrontmatter?: (location: SkillMdLocation<T>) => boolean
): SkillMdLocation<T> | undefined {
  const candidates: SkillMdCandidate<SkillMdLocation<T>>[] = [];
  // 深度优先收集全部 SKILL.md 候选；路径由祖先 label 与自身 label 以 / 拼接（根级文件深度为 1）
  const collect = (nodes: T[], ancestors: T[], parentPath: string): void => {
    for (const node of nodes) {
      const path = parentPath ? `${parentPath}/${node.label ?? ''}` : node.label ?? '';
      if (isMacOsMetadata(path)) {
        continue;
      }
      if (isSkillMdNode(node)) {
        candidates.push({ path, value: { node, ancestors } });
      }
      const children = (node.children ?? []) as T[];
      if (children.length > 0) {
        collect(children, [...ancestors, node], path);
      }
    }
  };
  collect(tree, [], '');
  candidates.sort(byDepthThenPath);
  const selected = selectSkillMdCandidate(candidates, (candidate) => hasFrontmatter?.(candidate.value) ?? false);
  return selected?.value;
}

function isSkillMdNode(node: SkillTreeNodeLike): boolean {
  return !node.isDir && (node.label ?? '').toLowerCase() === SKILL_MD_FILE_NAME.toLowerCase();
}

/**
 * 解析 SKILL.md 的 YAML frontmatter，取顶层 name、description（导入预览与 hasValid 判定）。
 * 与后端 ZipValidationUtils.parseYamlFrontmatter 对齐：
 * 1. 用 yaml 库解析（对应 SnakeYAML SafeConstructor），引号标量去引号，列表/flow/null 按类型取值；
 * 2. name、description 归一化为 trim 后的字符串（非字符串走与 Java String.valueOf 相同的 toString，
 *    null/缺失保持为空）；hasValid 仍只要求这两项非空（与后端 isSkillMdWithFrontmatter 一致，
 *    compatibility 后端也归一化但不参与该判定，前端预览同样不使用）；
 * 3. 非法 YAML（未加引号的 ": "、Tab 缩进等）回退逐行解析，避免格式放宽后反而新增拒绝。
 * 导入弹窗展示与详情页 locateSkillMdEntry / findSkillMdNode / hasValidSkillMdFrontmatter 共用本函数。
 * 无 frontmatter（起始 --- 不在文件开头，或找不到行首的结束 ---）时两字段均为空串。
 */
export function parseSkillMdFrontmatter(content: string): { name: string; description: string } {
  const frontmatterText = extractFrontmatterText(content);
  if (frontmatterText == null) {
    return { name: '', description: '' };
  }

  let parsed: Record<string, unknown>;
  try {
    parsed = asStringKeyMap(parseYaml(frontmatterText, { uniqueKeys: false }));
  } catch {
    parsed = parseFrontmatterByLines(frontmatterText);
  }
  return {
    name: normalizeTextField(parsed['name']),
    description: normalizeTextField(parsed['description']),
  };
}

/**
 * 提取 frontmatter 文本：起始 --- 在文件开头，结束 --- 必须在行首（前面是换行符），
 * 避免匹配 block scalar 内容中的缩进 ---。无 frontmatter 时返回 null。
 */
function extractFrontmatterText(content: string): string | null {
  if (!content.startsWith('---')) {
    return null;
  }
  let endFront = -1;
  let searchFrom = 3;
  while (true) {
    const pos = content.indexOf('---', searchFrom);
    if (pos === -1) {
      break;
    }
    if (pos > 0 && content[pos - 1] === '\n') {
      endFront = pos;
      break;
    }
    searchFrom = pos + 3;
  }
  return endFront === -1 ? null : content.substring(3, endFront).trim();
}

function asStringKeyMap(loaded: unknown): Record<string, unknown> {
  if (!loaded || typeof loaded !== 'object' || Array.isArray(loaded)) {
    return {};
  }
  const result: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(loaded as Record<string, unknown>)) {
    result[String(key)] = value;
  }
  return result;
}

/**
 * 将 name/description/compatibility 统一转为去除首尾空白的字符串（null/缺失保持空串）。
 * 非 string（数字、布尔、列表、flow map）按 Java String.valueOf / AbstractCollection.toString 处理，
 * 与 ZipValidationUtils.normalizeTextField 一致。
 */
function normalizeTextField(value: unknown): string {
  if (value === undefined || value === null) {
    return '';
  }
  return stringifyYamlValue(value).trim();
}

function stringifyYamlValue(value: unknown): string {
  if (value === undefined || value === null) {
    return 'null';
  }
  if (typeof value === 'string') {
    return value;
  }
  if (typeof value === 'number' || typeof value === 'boolean' || typeof value === 'bigint') {
    return String(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => stringifyYamlValue(item)).join(', ')}]`;
  }
  if (typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>);
    return `{${entries.map(([key, nested]) => `${key}=${stringifyYamlValue(nested)}`).join(', ')}}`;
  }
  return String(value);
}

/**
 * 逐行解析 frontmatter（yaml 解析失败时的回退方案）。
 * 只解析顶层 key: value，跳过缩进行（列表项/嵌套字段）与注释行；
 * 支持 | / > block scalar（含 chomping indicator），兼容 CRLF 换行。
 */
function parseFrontmatterByLines(frontmatterText: string): Record<string, unknown> {
  const result: Record<string, unknown> = {};
  const lines = frontmatterText.split('\n');
  let i = 0;
  while (i < lines.length) {
    const rawLine = lines[i] ?? '';
    if (rawLine.length > 0 && (rawLine.charAt(0) === ' ' || rawLine.charAt(0) === '\t')) {
      i++;
      continue;
    }

    const line = rawLine.trim();
    if (!line || line.startsWith('#')) {
      i++;
      continue;
    }

    const colonIndex = line.indexOf(':');
    if (colonIndex > 0) {
      const key = line.substring(0, colonIndex).trim();
      let value = line.substring(colonIndex + 1).trim();
      const isBlockScalar =
        value === '|' || value === '>' || value === '|-' || value === '|+' || value === '>-' || value === '>+';
      if (isBlockScalar) {
        const isFolded = value.startsWith('>');
        const blockLines: string[] = [];
        i++;
        let firstLine = true;
        let lastWasBlankLine = false;
        while (i < lines.length) {
          const bl = lines[i] ?? '';
          const blTrimmed = bl.replace(/\r$/, '');
          if (blTrimmed.length === 0) {
            i++;
            if (blockLines.length > 0) {
              blockLines.push('\n');
            }
            lastWasBlankLine = true;
            continue;
          }
          if (bl.charAt(0) === ' ' || bl.charAt(0) === '\t') {
            if (!firstLine && !lastWasBlankLine) {
              blockLines.push(isFolded ? ' ' : '\n');
            }
            blockLines.push(bl.trim());
            firstLine = false;
            lastWasBlankLine = false;
            i++;
          } else {
            break;
          }
        }
        result[key] = blockLines.join('').trim();
        continue;
      }
      result[key] = value;
    }
    i++;
  }
  return result;
}

/**
 * SKILL.md 内容是否带有效 frontmatter：解析出的 name、description 均 trim 后非空（与导入弹窗口径一致）
 */
export function hasValidSkillMdFrontmatter(content: string): boolean {
  const { name, description } = parseSkillMdFrontmatter(content);
  return !!name.trim() && !!description.trim();
}
