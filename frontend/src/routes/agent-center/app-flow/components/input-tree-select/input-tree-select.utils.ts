/**
 * input-tree-select 纯函数：类型兼容表、叶子禁用、高亮克隆。
 * 组件与单测共用，避免 spec 内重实现导致回归测不到。
 */

/** 通配符：期望为 string 时兼容任意上游类型（runtime 统一 str() 强转） */
export const ANY_COMPATIBLE_TYPE = '*';
/** 通配符：未声明元素类型的裸 array 兼容任意 array<*> */
export const ANY_ARRAY_COMPATIBLE_TYPE = 'array<*>';

/**
 * 与后端 WorkflowValidationService.isRefTypeCompatible 对齐：
 * 支持 string 强转、裸 array 兼容 array<*>、integer -> number、| 联合类型及 file/*。
 * 注：含 string 的联合类型（如 string | null、string | object）沿用 string 放宽以兼容可选参数；
 * 若 MCP schema 为 object | string 且传入标量，运行时 _convert_one_of_type 按声明顺序尝试可能会报错。
 */
export function getCompatibleTypes(type: string): string[] {
  const t = type?.toLowerCase()?.trim();
  if (!t) {
    return [];
  }
  if (t.includes('|')) {
    const merged = t
      .split('|')
      .map(part => part.trim())
      .filter(Boolean)
      .flatMap(part => getCompatibleTypes(part));
    return Array.from(new Set(merged));
  }
  const fileSubTypes = ['default', 'doc', 'txt', 'excel', 'ppt', 'image', 'audio', 'video'];
  if (t === 'string') {
    return [ANY_COMPATIBLE_TYPE, 'string', ...fileSubTypes.map(s => `file/${s}`)];
  }
  if (t === 'array') {
    return ['array', ANY_ARRAY_COMPATIBLE_TYPE];
  }
  if (t === 'array<string>') {
    return ['array<string>', ...fileSubTypes.map(s => `array<file/${s}>`)];
  }
  if (t === 'number') {
    return ['number', 'integer'];
  }
  if (t === 'array<number>') {
    return ['array<number>', 'array<integer>'];
  }
  if (t === 'file/default') {
    return fileSubTypes.map(s => `file/${s}`);
  }
  if (t === 'array<file/default>') {
    return fileSubTypes.map(s => `array<file/${s}>`);
  }
  return [t];
}

/**
 * 叶子按兼容类型禁用；中间节点保持可展开（disabled=false），
 * 类型不兼容时打 selectDisabled，禁止选中但仍可展开到嵌套同类型字段。
 */
export function setDifferentTypeDisabledEacl(list: any[], compatible: string[]): any[] {
  const allowAny = compatible.includes(ANY_COMPATIBLE_TYPE);
  const allowAnyArray = compatible.includes(ANY_ARRAY_COMPATIBLE_TYPE);
  return (list || []).map(item => {
    const hasChildren = !!item.children?.length;
    const itemType = String(item.type ?? '').toLowerCase();
    const matched =
      allowAny ||
      compatible.includes(itemType) ||
      (allowAnyArray && itemType.startsWith('array<'));
    const typeMismatch = itemType.length > 0 && !matched;
    if (hasChildren) {
      item.disabled = false;
      item.selectDisabled = typeMismatch;
      item.children = setDifferentTypeDisabledEacl(item.children, compatible);
    } else {
      item.disabled = typeMismatch;
      item.selectDisabled = typeMismatch;
    }
    return item;
  });
}

/** 当前节点是否为已选引用（按 ref_node_id + ref_var_name，不依赖对象引用） */
export function isNodeSelected(value: any, node: any): boolean {
  const selected = value?.[0];
  if (!selected || !node) {
    return false;
  }
  return selected.ref_node_id === node.ref_node_id && selected.ref_var_name === node.ref_var_name;
}

/**
 * 克隆二级树并只在副本上打 selected/expanded，避免多字段共享 options 时高亮串色。
 * selectedKeys 会被原地追加选中节点的 key。
 */
export function cloneTreeWithSelection(
  nodes: any[],
  value: any,
  selectedKeys: string[] = [],
): { tree: any[]; selectedKeys: string[] } {
  if (!nodes?.length) {
    return { tree: [], selectedKeys };
  }
  const tree = nodes.map(node => {
    const selected = isNodeSelected(value, node);
    const cloned: any = {
      ...node,
      selected,
      expanded: true,
      children: node.children ? cloneTreeWithSelection(node.children, value, selectedKeys).tree : undefined,
    };
    if (selected && cloned.key != null) {
      selectedKeys.push(String(cloned.key));
    }
    return cloned;
  });
  return { tree, selectedKeys };
}

/** 节点是否允许作为引用选中（展开不受影响） */
export function isNodeRefSelectable(node: any): boolean {
  if (!node) {
    return false;
  }
  if (node.disabled === true || node.selectDisabled === true) {
    return false;
  }
  return true;
}

/** 将字段声明规范化为 input-tree-select 的 specifyType，区分数组/对象 schema 避免 array<undefined> */
export function resolveRefSpecifyType(refInfo: { type?: string; schema?: any } | null | undefined): string {
  let type: string = refInfo?.type ?? '';
  if (type === 'array') {
    if (Array.isArray(refInfo?.schema)) {
      return 'array<object>';
    }
    const elemType = refInfo?.schema?.type as string | undefined;
    if (elemType) {
      type = `${type}<${elemType}>`;
    }
  }
  return type;
}
