/**
 * AgentDataService 预览调试入参值作用域（issue #1805 评审加固）：
 * - 同智能体写入累积 editedKeys（用户多次编辑均保留）；
 * - 切换智能体重置 editedKeys 与调试值作用域，防同名变量凭证串用。
 */
import { AgentDataService } from "../services/agent-center/agent-data.service";

function debugVar(key: string, value: string) {
  return { key, value, type: "string", description: "", isRight: true };
}

describe("AgentDataService preview debug scope", () => {
  it("首次写入设置 agentId 并记录 editedKeys", () => {
    const service = new AgentDataService();
    service.setInputMemoryInPreviewDebugger([debugVar("Authorization", "Bearer x")], {
      agentId: "agent-1",
      editedKeys: ["Authorization"],
    });
    expect(service.getInputMemoryInPreviewDebuggerAgentId()).toBe("agent-1");
    expect(service.getInputMemoryInPreviewDebuggerEditedKeys()).toEqual(["Authorization"]);
    expect(service.getInputMemoryInPreviewDebugger()[0].value).toBe("Bearer x");
  });

  it("同智能体写入累积 editedKeys（后续编辑不清掉之前的标记）", () => {
    const service = new AgentDataService();
    service.setInputMemoryInPreviewDebugger([debugVar("A", "1")], {
      agentId: "agent-1",
      editedKeys: ["A"],
    });
    service.setInputMemoryInPreviewDebugger([debugVar("B", "2")], {
      agentId: "agent-1",
      editedKeys: ["B"],
    });
    expect(service.getInputMemoryInPreviewDebuggerEditedKeys().sort()).toEqual(["A", "B"]);
  });

  it("切换智能体重置 editedKeys（防跨智能体凭证串用）", () => {
    const service = new AgentDataService();
    service.setInputMemoryInPreviewDebugger([debugVar("Authorization", "Bearer agent-a")], {
      agentId: "agent-1",
      editedKeys: ["Authorization"],
    });
    service.setInputMemoryInPreviewDebugger([], { agentId: "agent-2" });
    expect(service.getInputMemoryInPreviewDebuggerEditedKeys()).toEqual([]);
    expect(service.getInputMemoryInPreviewDebuggerAgentId()).toBe("agent-2");
  });

  it("不传 scope 时保持旧行为（值透传、不改变作用域元数据）", () => {
    const service = new AgentDataService();
    service.setInputMemoryInPreviewDebugger([debugVar("A", "1")], { agentId: "agent-1" });
    service.setInputMemoryInPreviewDebugger([debugVar("A", "2")]);
    expect(service.getInputMemoryInPreviewDebugger()[0].value).toBe("2");
    expect(service.getInputMemoryInPreviewDebuggerAgentId()).toBe("agent-1");
  });
});
