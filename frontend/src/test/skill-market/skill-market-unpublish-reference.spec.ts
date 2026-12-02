/**
 * bug1733 review2：下架动作决策纯函数 + i18n key 真实语言包校验。
 *
 * 从 SkillMarketComponent 抽出 decideUnpublishAction 为独立纯函数（unpublish-action.util.ts），
 * spec 直接 import 测真实断言（非自证式字面量），任何实现回退都会导致用例失败。
 * i18n key 从真实语言包 json 读取校验（非 spec 内死字典），确保 key 在语言包中真实存在。
 */
import { decideUnpublishAction } from '@routes/skill-market/skill-market-component/unpublish-action.util';
import zhJson from '../../assets/i18n/zh-CN/agent-center.json';
import enJson from '../../assets/i18n/en-US/agent-center.json';

const zhDict: any = zhJson;
const enDict: any = enJson;

describe('bug1733 review2 - decideUnpublishAction 纯函数三分支', () => {
  it('查询失败 → blocked（阻断，不弹确认，不静默放行）', () => {
    // 任何错误（网络/后端异常）→ 阻断。回退到"静默走通用确认"的旧行为会返 'confirm'，本断言失败
    expect(decideUnpublishAction(null, true)).toBe('blocked');
    expect(decideUnpublishAction(null, new Error('network'))).toBe('blocked');
  });

  it('查询成功 + count=0 → confirm（通用确认）', () => {
    expect(decideUnpublishAction({ count: 0, relations: [] }, null)).toBe('confirm');
  });

  it('查询成功 + count>0 → refs-modal（DeleteRefsModalComponent 引用列表弹窗）', () => {
    // count>0 必须走 refs-modal；回退到"动态文案 nzModal.confirm"的旧行为会返 'confirm'，本断言失败
    expect(decideUnpublishAction({ count: 1, relations: [{ app_type: 'agent' }] }, null)).toBe('refs-modal');
    expect(decideUnpublishAction({ count: 150, relations: [{ app_type: 'agent' }, { app_type: 'workflow' }] }, null)).toBe('refs-modal');
  });

  it('查询成功 + count>0 但 relations 空 → blocked（不放行 confirm：不展示引用数不知情下架；也不弹空列表 DeleteRefsModalComponent 跳过 DELETE）', () => {
    // count>0 但 relations 空（截断/数据异常）→ 阻断，不放行 confirm（通用确认不展示引用数）
    expect(decideUnpublishAction({ count: 150, relations: [] }, null)).toBe('blocked');
    expect(decideUnpublishAction({ count: 1, relations: null }, null)).toBe('blocked');
  });

  it('查询成功 + count 缺失或响应异常 → blocked（不兜底为 0 放行，异常成功响应可能是后端 bug）', () => {
    expect(decideUnpublishAction({}, null)).toBe('blocked');
    expect(decideUnpublishAction(null, null)).toBe('blocked');
    expect(decideUnpublishAction(undefined, null)).toBe('blocked');
    expect(decideUnpublishAction({ relations: [] }, null)).toBe('blocked'); // 缺 count
  });

  it('查询成功 + count=0 但 relations 非空（矛盾响应）→ blocked（不静默走无引用通用确认放行）', () => {
    // count=0 但 relations 含引用项（后端 bug 矛盾响应）→ 阻断，不静默当无引用放行
    expect(decideUnpublishAction({ count: 0, relations: [{ app_type: 'agent' }] }, null)).toBe('blocked');
    expect(decideUnpublishAction({ count: 0, relations: [{ app_type: 'workflow' }] }, null)).toBe('blocked');
  });
});

describe('bug1733 review2 - i18n key 真实语言包存在性', () => {
  it('zh-CN: 引用检查失败文案存在且语义完整', () => {
    const msg = zhDict.plaza_offshelf_reference_check_failed;
    expect(msg).toBeTruthy();
    expect(msg).toContain('失败');
    expect(msg).toContain('重试');
  });

  it('en-US: 引用检查失败文案存在且语义完整', () => {
    const msg = enDict.plaza_offshelf_reference_check_failed;
    expect(msg).toBeTruthy();
    expect(msg.toLowerCase()).toContain('fail');
    expect(msg.toLowerCase()).toContain('retry');
  });

  it('zh-CN/en-US: 引用列表查询失败文案存在（翻页失败用）', () => {
    expect(zhDict.plaza_offshelf_references_query_failed).toBeTruthy();
    expect(enDict.plaza_offshelf_references_query_failed).toBeTruthy();
  });

  it('zh-CN/en-US: DeleteRefsModal alertText 文案存在（有引用分支用）', () => {
    expect(zhDict.plaza_offshelf_referenced_alert).toBeTruthy();
    expect(enDict.plaza_offshelf_referenced_alert).toBeTruthy();
  });

  it('zh-CN/en-US: 通用确认 + 下架按钮文案存在（无引用分支用）', () => {
    expect(zhDict.plaza_offshelf_confirm).toBeTruthy();
    expect(enDict.plaza_offshelf_confirm).toBeTruthy();
    expect(zhDict.plaza_offshelf).toBeTruthy();
    expect(enDict.plaza_offshelf).toBeTruthy();
  });

  it('已删的死配置 key 不再存在于语言包（plaza_offshelf_referenced_prefix 等 6 个）', () => {
    const deadKeys = [
      'plaza_offshelf_referenced_prefix',
      'plaza_offshelf_referenced_summary',
      'plaza_offshelf_referenced_total',
      'plaza_offshelf_referenced_names',
      'plaza_offshelf_referenced_name_separator',
      'plaza_offshelf_referenced_no_names',
    ];
    deadKeys.forEach(k => {
      expect(zhDict[k]).toBeUndefined();
      expect(enDict[k]).toBeUndefined();
    });
  });
});
