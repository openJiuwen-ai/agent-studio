/**
 * #1735：config-tools 保存插件时 tool_version 取值语义回归测试。
 *
 * 锁定 triggerSavePlugins 的版本解析口径（实现已抽到 config-tools.utils.resolveToolVersionForSave）：
 * - 新增插件（无 resource_version 属性）取 last_version_id（添加弹窗已锚定广场 plaza_version_id）；
 * - 存量引用的 resource_version 为 null（跟随最新）时原样保留，不被规范化为固定版本；
 * - 存量引用的 resource_version 为具体版本字符串时原样保留。
 */
import { resolveToolVersionForSave } from '../../routes/agent-center/app-agent/components/config-tools/config-tools.utils';

describe('#1735 config-tools 保存插件 tool_version 取值', () => {
  it('新增插件（resource_version 为 undefined）取锚定版本 last_version_id', () => {
    expect(resolveToolVersionForSave({ last_version_id: 'anchor-id' })).toBe('anchor-id');
  });

  it('存量引用 resource_version=null（跟随最新）原样保留为 null', () => {
    expect(
      resolveToolVersionForSave({ resource_version: null, last_version_id: 'anchor-id' }),
    ).toBeNull();
  });

  it('存量引用 resource_version 为具体版本时原样保留，不被锚定版本覆盖', () => {
    expect(
      resolveToolVersionForSave({ resource_version: 'v1-id', last_version_id: 'anchor-id' }),
    ).toBe('v1-id');
  });

  it('新增插件且无 last_version_id 时返回 undefined（不捏造版本）', () => {
    expect(resolveToolVersionForSave({})).toBeUndefined();
  });
});
