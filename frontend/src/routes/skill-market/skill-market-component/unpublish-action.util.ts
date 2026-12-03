/**
 * bug1733 review2：下架动作决策纯函数。
 *
 * 从 SkillMarketComponent 抽出为独立纯函数（不依赖组件/装饰器），便于单测真实断言。
 * 入参：引用查询结果（queryResult）或查询错误（queryError）；
 * 返回：
 *   'blocked-error'（查询失败/响应异常，可重试）—— 弹"引用检查失败,请重试"
 *   'blocked-inconsistent'（查询成功但 count 与 relations 不一致，重试必然复现）—— 弹"引用数据异常,请联系管理员"
 *   'confirm'（无引用通用确认）
 *   'refs-modal'（有引用 DeleteRefsModalComponent）
 */
export type UnpublishAction = 'blocked-error' | 'blocked-inconsistent' | 'confirm' | 'refs-modal';

export function decideUnpublishAction(queryResult: any, queryError: any): UnpublishAction {
  // 查询失败 → blocked-error（可重试）
  if (queryError) {
    return 'blocked-error';
  }
  // 查询成功但响应异常（null/undefined/缺 count 字段）→ blocked-error（异常响应,可重试）
  if (!queryResult || typeof queryResult.count !== 'number') {
    return 'blocked-error';
  }
  const count = queryResult.count;
  const relations = queryResult.relations || [];
  // count>0 且有引用项 → 引用列表弹窗
  if (count > 0) {
    return relations.length > 0 ? 'refs-modal' : 'blocked-inconsistent';
  }
  // count=0：relations 空 → 通用确认；relations 非空 → 数据不一致（重试必然复现）
  return relations.length === 0 ? 'confirm' : 'blocked-inconsistent';
}
