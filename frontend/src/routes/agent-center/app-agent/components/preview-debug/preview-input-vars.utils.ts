/**
 * 预览调试入参变量合并（issue #1805）。
 *
 * 调试面板填写的入参变量值是"调试会话级"临时值：保存智能体（如配置插件
 * 参数引用）会触发 loadAgent → 用 DSL 默认值重建调试入参，用户已填的值
 * 被空默认值覆盖；随后调试请求以空串发送全部变量，运行时默认值回退被
 * 空值键阻断，动态凭证 {{inputs.*}} 绑定无值可取 → 上游 401。
 *
 * 合并语义：调试中已填的非空值优先保留；DSL 默认值仅填充未提供（空/缺失）
 * 的变量；以 DSL 变量集合为准（已删除的变量不再发送）。
 */
import { MemoryVariableInputParamType } from "@routes/agent-center/interfaces/agent/app-agent.interface";
import { InputVarInfo } from "@routes/agent-center/types/my-workspace.types";

/** 调试面板值是否"已提供"（非 undefined/null/纯空白串）。 */
export function isProvidedDebugValue(value: unknown): boolean {
  if (value === undefined || value === null) {
    return false;
  }
  return !(typeof value === "string" && value.trim() === "");
}

function indexDebugVars(
  debugVars: MemoryVariableInputParamType[] | null | undefined,
): Map<string, MemoryVariableInputParamType> {
  const debugByKey = new Map<string, MemoryVariableInputParamType>();
  (debugVars || []).forEach((item) => {
    if (item && item.key) {
      debugByKey.set(item.key, item);
    }
  });
  return debugByKey;
}

/**
 * 合并调试值到 DSL 入参变量声明，返回预览调试应发送的入参列表。
 *
 * 类型/描述以 DSL 为权威来源。调试值仅在"用户显式编辑过该变量"（editedKeys）
 * 且值非空时保留；其余变量一律取 DSL 默认值——避免把 DSL 初始化值固化后
 * 无法跟随默认值更新，也避免上一个智能体的调试值串入。editedKeys 缺省为
 * undefined 时按旧行为保留全部非空调试值（仅供兼容，业务调用方须显式传入）。
 */
export function mergeDebugInputVars(
  debugVars: MemoryVariableInputParamType[] | null | undefined,
  dslVars: InputVarInfo[] | null | undefined,
  editedKeys?: readonly string[] | null,
): MemoryVariableInputParamType[] {
  const debugByKey = indexDebugVars(debugVars);
  const edited = editedKeys ? new Set(editedKeys) : null;
  const merged: MemoryVariableInputParamType[] = [];
  (dslVars || []).forEach((dsl) => {
    const debug = debugByKey.get(dsl.variable_key);
    const useDebugValue = debug !== undefined
      && isProvidedDebugValue(debug.value)
      && (edited === null || edited.has(dsl.variable_key));
    merged.push({
      key: dsl.variable_key,
      value: useDebugValue && debug ? debug.value : dsl.default_value,
      type: dsl.input_type,
      description: dsl.description,
      isRight: true,
    });
  });
  return merged;
}

/**
 * 将调试中已填的非空值应用到弹窗副本（VIEW 模式打开时初始化用），
 * 避免弹窗重开显示旧 DSL 值、确认后被写回覆盖调试值。
 */
export function applyDebugValues(
  copyVars: MemoryVariableInputParamType[] | null | undefined,
  debugVars: MemoryVariableInputParamType[] | null | undefined,
): MemoryVariableInputParamType[] {
  const debugByKey = indexDebugVars(debugVars);
  return (copyVars || []).map((item) => {
    const debug = debugByKey.get(item.key);
    if (debug && isProvidedDebugValue(debug.value)) {
      return { ...item, value: debug.value };
    }
    return { ...item };
  });
}
