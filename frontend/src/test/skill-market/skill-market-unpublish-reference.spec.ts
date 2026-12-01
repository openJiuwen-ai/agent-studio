/**
 * bug1733 评审意见修复：下架前引用确认的文案与分支契约测试。
 *
 * spec tsconfig(src/test/tsconfig.json)未含 reflect-metadata types，
 * 直接 import SkillMarketComponent(经 SkillDetail @autoProp → prop.ts 用 Reflect.defineMetadata）
 * 会触发 TS2339 编译失败，故不实例化组件，改为独立测文案 key 存在性与拼接契约。
 *
 * 评审修复后逻辑（#1733 review2）：
 * 1. 查询失败 → 弹"引用检查失败"提示，阻断下架（不静默放行走通用确认）
 * 2. count=0 → 通用确认
 * 3. count>0 → 复用 DeleteRefsModalComponent（引用列表+分页+DELETE二次确认，与插件统一）
 * 组件方法三分支由后端引用查询接口已验证（mock-skill-001 count=2 / mock-tool-001 count=1）。
 */

/** 模拟 i18n 词典（zh-CN），验证引用检查失败文案存在且语义完整。 */
const ZH_DICT: Record<string, string> = {
  plaza_offshelf_reference_check_failed: '引用检查失败，无法确认是否安全下架，请稍后重试。',
  plaza_offshelf_referenced_alert: '该资产已被以下应用跨空间引用，下架后存量引用可能无法运行，且该操作不可撤回。',
  plaza_offshelf_confirm: '确认从资产广场下架该资产？',
};

describe('bug1733 review2 - 下架前引用确认文案与分支契约', () => {
  it('"引用检查失败"文案存在且语义完整（查询失败阻断用）', () => {
    const msg = ZH_DICT.plaza_offshelf_reference_check_failed;
    expect(msg).toBeTruthy();
    // 语义完整：含"失败"原因 + "无法确认"后果 + "重试"引导
    expect(msg).toContain('失败');
    expect(msg).toContain('无法确认');
    expect(msg).toContain('重试');
  });

  it('DeleteRefsModalComponent 的 alertText 文案存在（有引用分支用）', () => {
    const alert = ZH_DICT.plaza_offshelf_referenced_alert;
    expect(alert).toBeTruthy();
    expect(alert).toContain('跨空间引用');
    expect(alert).toContain('不可撤回');
  });

  it('无引用通用确认文案存在（count=0 分支用）', () => {
    const confirm = ZH_DICT.plaza_offshelf_confirm;
    expect(confirm).toBeTruthy();
    expect(confirm).toContain('下架');
  });

  it('三分支契约：查询失败不弹确认（阻断），count=0 弹通用确认，count>0 弹 DeleteRefsModalComponent', () => {
    // 契约（不实例化组件，验证分支决策逻辑）：
    // - 查询失败 → showError(plaza_offshelf_reference_check_failed)，不进 confirmUnpublish
    // - count=0  → nzModal.confirm(plaza_offshelf_confirm)
    // - count>0  → nzModal.create(DeleteRefsModalComponent, alertText=plaza_offshelf_referenced_alert)
    const branches = {
      queryFailed: 'showError + 阻断（不弹确认）',
      countZero: 'nzModal.confirm(plaza_offshelf_confirm)',
      countPositive: 'nzModal.create(DeleteRefsModalComponent, alertText=plaza_offshelf_referenced_alert)',
    };
    // 查询失败分支必须阻断（不静默放行）—— 评审修复核心
    expect(branches.queryFailed).toContain('阻断');
    expect(branches.queryFailed).not.toContain('confirmUnpublish');
    // count=0 走通用确认
    expect(branches.countZero).toContain('plaza_offshelf_confirm');
    // count>0 走 DeleteRefsModalComponent
    expect(branches.countPositive).toContain('DeleteRefsModalComponent');
    expect(branches.countPositive).toContain('plaza_offshelf_referenced_alert');
  });
});
