/**
 * 插件引用类型过滤：import 真实 getCompatibleTypes / setDifferentTypeDisabledEacl。
 * 覆盖 bug 5142740。
 */
import {
  getCompatibleTypes,
  isNodeRefSelectable,
  resolveRefSpecifyType,
  setDifferentTypeDisabledEacl,
} from '../routes/agent-center/app-flow/components/input-tree-select/input-tree-select.utils';

describe('plugin ref type filter helpers', () => {
  it('integer 入参应禁用 string 叶子，保留 object 可展开但不可选', () => {
    const compatible = getCompatibleTypes('integer');
    const tree = setDifferentTypeDisabledEacl(
      [
        {
          type: 'object',
          name: 'sys',
          children: [
            { type: 'string', name: 'user_id', key: 'u1' },
            { type: 'integer', name: 'dialogue_count', key: 'd1' },
          ],
        },
        { type: 'string', name: 'query', key: 'q1' },
      ],
      compatible,
    );
    expect(tree[0].disabled).toBe(false);
    expect(tree[0].selectDisabled).toBe(true);
    expect(isNodeRefSelectable(tree[0])).toBe(false);
    expect(tree[0].children[0].disabled).toBe(true);
    expect(tree[0].children[1].disabled).toBe(false);
    expect(isNodeRefSelectable(tree[0].children[1])).toBe(true);
    expect(tree[1].disabled).toBe(true);
  });

  it('嵌套 object 类型不匹配时 selectDisabled，子叶子仍可按类型选', () => {
    const compatible = getCompatibleTypes('integer');
    const tree = setDifferentTypeDisabledEacl(
      [
        {
          type: 'object',
          name: 'sys',
          children: [
            {
              type: 'object',
              name: 'sub',
              children: [{ type: 'integer', name: 'n', key: 'n1' }],
            },
          ],
        },
      ],
      compatible,
    );
    expect(tree[0].selectDisabled).toBe(true);
    expect(tree[0].children[0].disabled).toBe(false);
    expect(tree[0].children[0].selectDisabled).toBe(true);
    expect(tree[0].children[0].children[0].disabled).toBe(false);
  });

  it('string 入参可兼容 file/image 与 file/video', () => {
    const compatible = getCompatibleTypes('string');
    expect(compatible).toContain('string');
    expect(compatible).toContain('file/image');
    expect(compatible).toContain('file/video');
    const tree = setDifferentTypeDisabledEacl(
      [
        { type: 'file/image', name: 'img', key: 'i1' },
        { type: 'file/video', name: 'vid', key: 'v1' },
      ],
      compatible,
    );
    expect(tree[0].disabled).toBe(false);
    expect(isNodeRefSelectable(tree[0])).toBe(true);
    expect(tree[1].disabled).toBe(false);
    expect(isNodeRefSelectable(tree[1])).toBe(true);
  });

  it('object 入参可选中同类型中间节点', () => {
    const compatible = getCompatibleTypes('object');
    const tree = setDifferentTypeDisabledEacl(
      [{ type: 'object', name: 'sys', children: [{ type: 'string', name: 'q', key: 'q1' }] }],
      compatible,
    );
    expect(tree[0].disabled).toBe(false);
    expect(tree[0].selectDisabled).toBe(false);
    expect(isNodeRefSelectable(tree[0])).toBe(true);
  });

  it('string 入参应兼容 object（含子字段与空 object）及基础/数组类型', () => {
    const compatible = getCompatibleTypes('string');
    const tree = setDifferentTypeDisabledEacl(
      [
        {
          type: 'object',
          name: 'payload',
          key: 'o1',
          children: [{ type: 'string', name: 'b', key: 'b1' }],
        },
        { type: 'object', name: 'emptyObj', key: 'o2' },
        { type: 'integer', name: 'count', key: 'i1' },
        { type: 'number', name: 'score', key: 'n1' },
        { type: 'boolean', name: 'flag', key: 'f1' },
        { type: 'array<object>', name: 'items', key: 'a1' },
      ],
      compatible,
    );

    expect(tree[0].disabled).toBe(false);
    expect(tree[0].selectDisabled).toBe(false);
    expect(isNodeRefSelectable(tree[0])).toBe(true);
    expect(isNodeRefSelectable(tree[0].children[0])).toBe(true);
    for (let i = 1; i < tree.length; i++) {
      expect(tree[i].disabled).toBe(false);
      expect(tree[i].selectDisabled).toBe(false);
      expect(isNodeRefSelectable(tree[i])).toBe(true);
    }
  });

  it('number 入参应兼容 integer 与 array<integer>，禁用 string 与 object', () => {
    const numberTree = setDifferentTypeDisabledEacl(
      [
        { type: 'integer', name: 'count', key: 'i1' },
        { type: 'number', name: 'score', key: 'n1' },
        { type: 'string', name: 'query', key: 's1' },
        { type: 'object', name: 'payload', key: 'o1' },
      ],
      getCompatibleTypes('number'),
    );
    expect(isNodeRefSelectable(numberTree[0])).toBe(true);
    expect(isNodeRefSelectable(numberTree[1])).toBe(true);
    expect(isNodeRefSelectable(numberTree[2])).toBe(false);
    expect(isNodeRefSelectable(numberTree[3])).toBe(false);

    const arrNumberTree = setDifferentTypeDisabledEacl(
      [
        { type: 'array<integer>', name: 'counts', key: 'ai1' },
        { type: 'array<string>', name: 'texts', key: 'as1' },
      ],
      getCompatibleTypes('array<number>'),
    );
    expect(isNodeRefSelectable(arrNumberTree[0])).toBe(true);
    expect(isNodeRefSelectable(arrNumberTree[1])).toBe(false);
  });

  it('MCP 联合类型按 | 拆分，匹配任一成员类型即可选中', () => {
    const objOrNullTree = setDifferentTypeDisabledEacl(
      [
        { type: 'object', name: 'payload', key: 'o1' },
        { type: 'string', name: 'query', key: 's1' },
      ],
      getCompatibleTypes('object | null'),
    );
    expect(isNodeRefSelectable(objOrNullTree[0])).toBe(true);
    expect(isNodeRefSelectable(objOrNullTree[1])).toBe(false);

    const strOrObjTree = setDifferentTypeDisabledEacl(
      [
        { type: 'object', name: 'payload', key: 'o1' },
        { type: 'string', name: 'query', key: 's1' },
      ],
      getCompatibleTypes('string | object'),
    );
    expect(isNodeRefSelectable(strOrObjTree[0])).toBe(true);
    expect(isNodeRefSelectable(strOrObjTree[1])).toBe(true);

    const intOrNullTree = setDifferentTypeDisabledEacl(
      [
        { type: 'integer', name: 'count', key: 'i1' },
        { type: 'string', name: 'query', key: 's1' },
      ],
      getCompatibleTypes('integer | null'),
    );
    expect(isNodeRefSelectable(intOrNullTree[0])).toBe(true);
    expect(isNodeRefSelectable(intOrNullTree[1])).toBe(false);
  });

  it('object 入参仍应禁用 string 叶子，防止 string -> object 误放行', () => {
    const tree = setDifferentTypeDisabledEacl(
      [
        { type: 'string', name: 'query', key: 's1' },
        { type: 'object', name: 'payload', key: 'o1' },
      ],
      getCompatibleTypes('object'),
    );
    expect(isNodeRefSelectable(tree[0])).toBe(false);
    expect(isNodeRefSelectable(tree[1])).toBe(true);
  });

  it('裸 array（及 array | null）应兼容任意 array<*>，并禁用 string 与 object', () => {
    for (const declared of ['array', 'array | null']) {
      const tree = setDifferentTypeDisabledEacl(
        [
          { type: 'array<object>', name: 'items', key: 'ao1' },
          { type: 'array<string>', name: 'texts', key: 'as1' },
          { type: 'array<unknown>', name: 'raws', key: 'au1' },
          { type: 'array', name: 'bare', key: 'ab1' },
          { type: 'string', name: 'query', key: 's1' },
          { type: 'object', name: 'payload', key: 'o1' },
        ],
        getCompatibleTypes(declared),
      );
      expect(isNodeRefSelectable(tree[0])).toBe(true);
      expect(isNodeRefSelectable(tree[1])).toBe(true);
      expect(isNodeRefSelectable(tree[2])).toBe(true);
      expect(isNodeRefSelectable(tree[3])).toBe(true);
      expect(isNodeRefSelectable(tree[4])).toBe(false);
      expect(isNodeRefSelectable(tree[5])).toBe(false);
    }
  });

  it('resolveRefSpecifyType（getDifferentType）应区分数组/对象/空 schema，避免拼出 array<undefined>', () => {
    expect(resolveRefSpecifyType({ type: 'array', schema: [{ name: 'a', type: 'string' }] })).toBe('array<object>');
    expect(resolveRefSpecifyType({ type: 'array', schema: { type: 'integer' } })).toBe('array<integer>');
    expect(resolveRefSpecifyType({ type: 'array', schema: undefined })).toBe('array');
    expect(resolveRefSpecifyType({ type: 'array', schema: {} })).toBe('array');
    expect(resolveRefSpecifyType({ type: 'string' })).toBe('string');
    expect(resolveRefSpecifyType({ type: 'object', schema: [] })).toBe('object');
    expect(resolveRefSpecifyType({ type: 'string | object' })).toBe('string | object');
  });
});
