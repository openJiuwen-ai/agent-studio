/**
 * 预览调试入参变量合并（issue #1805）：
 * 调试面板已填的非空值不被 DSL 默认值（含空默认值）覆盖；
 * 保存智能体触发的 loadAgent 重整调试入参时保留用户填写的值，
 * 避免空串入参阻断运行时 IR 默认值回退、动态凭证 {{inputs.*}} 无值可取。
 *
 * 评审加固：只有用户显式编辑过的键（editedKeys）保留调试值，其余跟随 DSL
 * 默认值——DSL 默认值更新即时生效；跨智能体时由调用方传入空调试值/空编辑
 * 键集合，旧智能体凭证不迁移。
 */
import {
  applyDebugValues,
  buildDebugInputsPayload,
  isProvidedDebugValue,
  mergeDebugInputVars,
  resolveEditedKeys,
} from "../routes/agent-center/app-agent/components/preview-debug/preview-input-vars.utils";

function debugVar(key: string, value: string | number | boolean) {
  return { key, value, type: "string", description: "", isRight: true };
}

function dslVar(key: string, defaultValue: string) {
  return {
    variable_key: key,
    description: `${key} desc`,
    default_value: defaultValue,
    input_type: "string",
  };
}

describe("preview input vars merge (issue #1805)", () => {
  it("用户编辑过的非空值优先保留，不被 DSL 空默认值覆盖", () => {
    const merged = mergeDebugInputVars(
      [debugVar("Authorization", "Bearer I-token"), debugVar("mcp-session-id", "0b-session")],
      [dslVar("Authorization", ""), dslVar("mcp-session-id", "")],
      ["Authorization", "mcp-session-id"],
    );
    expect(merged.length).toBe(2);
    expect(merged[0].key).toBe("Authorization");
    expect(merged[0].value).toBe("Bearer I-token");
    expect(merged[1].value).toBe("0b-session");
  });

  it("未编辑的变量即使调试值非空也回退 DSL 默认值（DSL 默认值更新即时生效）", () => {
    const merged = mergeDebugInputVars(
      [debugVar("Authorization", "Bearer old-default")],
      [dslVar("Authorization", "Bearer new-default")],
      [],
    );
    expect(merged[0].value).toBe("Bearer new-default");
  });

  it("未填写的变量回退 DSL 默认值", () => {
    const merged = mergeDebugInputVars(
      [debugVar("Authorization", "")],
      [dslVar("Authorization", "Bearer dsl-default"), dslVar("mcp-session-id", "0b-dsl")],
      ["Authorization"],
    );
    expect(merged[0].value).toBe("Bearer dsl-default");
    expect(merged[1].value).toBe("0b-dsl");
  });

  it("空白串视为未提供，回退 DSL 默认值", () => {
    const merged = mergeDebugInputVars(
      [debugVar("Authorization", "   ")],
      [dslVar("Authorization", "Bearer dsl-default")],
      ["Authorization"],
    );
    expect(merged[0].value).toBe("Bearer dsl-default");
  });

  it("DSL 已删除的变量不再发送（以 DSL 集合为准）", () => {
    const merged = mergeDebugInputVars(
      [debugVar("gone", "stale"), debugVar("Authorization", "Bearer x")],
      [dslVar("Authorization", "")],
      ["gone", "Authorization"],
    );
    expect(merged.map((item) => item.key)).toEqual(["Authorization"]);
  });

  it("类型与描述以 DSL 为权威来源，值沿用用户编辑值", () => {
    const merged = mergeDebugInputVars(
      [{ key: "Authorization", value: "Bearer x", type: "old", description: "old desc", isRight: false }],
      [dslVar("Authorization", "")],
      ["Authorization"],
    );
    expect(merged[0].type).toBe("string");
    expect(merged[0].description).toBe("Authorization desc");
    expect(merged[0].value).toBe("Bearer x");
    expect(merged[0].isRight).toBe(true);
  });

  it("editedKeys 缺省时保持兼容语义：保留全部非空调试值", () => {
    const merged = mergeDebugInputVars(
      [debugVar("Authorization", "Bearer x"), debugVar("other", "v")],
      [dslVar("Authorization", "d"), dslVar("other", "d2")],
    );
    expect(merged[0].value).toBe("Bearer x");
    expect(merged[1].value).toBe("v");
  });

  it("applyDebugValues 仅用非空调试值覆盖弹窗副本", () => {
    const copy = [debugVar("Authorization", ""), debugVar("mcp-session-id", "")]
      .map((item) => ({ ...item, description: "dsl", type: "string" }));
    const applied = applyDebugValues(copy, [
      debugVar("Authorization", "Bearer I-token"),
      debugVar("mcp-session-id", ""),
    ]);
    expect(applied[0].value).toBe("Bearer I-token");
    expect(applied[1].value).toBe("");
    // 返回新数组，不污染入参
    expect(copy[0].value).toBe("");
  });

  it("isProvidedDebugValue 判定空值/空白/0/false", () => {
    expect(isProvidedDebugValue(undefined)).toBe(false);
    expect(isProvidedDebugValue(null)).toBe(false);
    expect(isProvidedDebugValue("")).toBe(false);
    expect(isProvidedDebugValue("  ")).toBe(false);
    expect(isProvidedDebugValue(0)).toBe(true);
    expect(isProvidedDebugValue(false)).toBe(true);
    expect(isProvidedDebugValue("tok")).toBe(true);
  });
});

describe("buildDebugInputsPayload 调试请求载荷 (issue #1805)", () => {
  it("未填（空/空白）变量不发送，运行时按键缺失回退默认值", () => {
    const payload = buildDebugInputsPayload([
      debugVar("Authorization", "   "),
      debugVar("mcp-session-id", ""),
    ]);
    expect(payload).toEqual({});
  });

  it("已填变量保留，0/false 等有效值不丢", () => {
    const payload = buildDebugInputsPayload([
      debugVar("Authorization", "Bearer x"),
      debugVar("count", 0),
      debugVar("enabled", false),
    ]);
    expect(payload).toEqual({ Authorization: "Bearer x", count: 0, enabled: false });
  });

  it("跳过无 key 的畸形条目", () => {
    const payload = buildDebugInputsPayload([
      { key: "", value: "x", type: "string", description: "", isRight: true },
      debugVar("Authorization", "Bearer x"),
    ]);
    expect(payload).toEqual({ Authorization: "Bearer x" });
  });
});

describe("resolveEditedKeys 编辑标记解析 (issue #1805 评审)", () => {
  it("本次修改且不同于 DSL 默认值 → 标记为编辑", () => {
    const edited = resolveEditedKeys(
      [debugVar("Authorization", "Bearer new")],
      [debugVar("Authorization", "")],
      new Map([["Authorization", ""]]),
      [],
    );
    expect(edited).toEqual(["Authorization"]);
  });

  it("改回 DSL 默认值 → 移除既有编辑标记（默认值更新不再失效）", () => {
    const edited = resolveEditedKeys(
      [debugVar("Authorization", "Bearer d1")],
      [debugVar("Authorization", "Bearer edited")],
      new Map([["Authorization", "Bearer d1"]]),
      ["Authorization"],
    );
    expect(edited).toEqual([]);
  });

  it("未变化的键不新增标记，既有标记保留", () => {
    const edited = resolveEditedKeys(
      [debugVar("Authorization", "Bearer x"), debugVar("other", "v")],
      [debugVar("Authorization", "Bearer x"), debugVar("other", "v")],
      new Map([["Authorization", ""], ["other", ""]]),
      ["Authorization"],
    );
    expect(edited).toEqual(["Authorization"]);
  });

  it("无打开基准（异常路径）不做增量判断，保持既有标记", () => {
    const edited = resolveEditedKeys(
      [debugVar("Authorization", "Bearer x")],
      [],
      new Map([["Authorization", ""]]),
      ["Authorization"],
    );
    expect(edited).toEqual(["Authorization"]);
  });
});
