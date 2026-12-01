/**
 * bug1733 review2：下架动作决策纯函数。
 *
 * 从 SkillMarketComponent 抽出为独立纯函数（不依赖组件/装饰器），便于单测真实断言。
 * 入参：引用查询结果（queryResult）或查询错误（queryError）；
 * 返回：'blocked'（查询失败阻断）| 'confirm'（无引用通用确认）| 'refs-modal'（有引用 DeleteRefsModalComponent）。
 */
export type UnpublishAction = 'blocked' | 'confirm' | 'refs-modal';

export function decideUnpublishAction(queryResult: any, queryError: any): UnpublishAction {
  // 查询失败 → 阻断（弹"引用检查失败"提示，不弹确认，不静默放行）
  if (queryError) {
    return 'blocked';
  }
  // 查询成功：count>0 且有引用项 → 引用列表弹窗；
  // count>0 但 relations 空（如被截断/数据异常）→ 通用确认（避免空列表 DeleteRefsModalComponent
  // 的 onConfirm 在 data.length=0 时跳过 DELETE 校验，致用户无输入就下架）
  const count = (queryResult && queryResult.count) || 0;
  const relations = (queryResult && queryResult.relations) || [];
  return count > 0 && relations.length > 0 ? 'refs-modal' : 'confirm';
}
