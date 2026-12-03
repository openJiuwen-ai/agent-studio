/**
 * #1785 MCP 导入待补配路径展示过滤回归：
 * 重复路径去重 + `/tools/*` 审计路径不展示（编辑页不再出现
 * 5 条重复 `/tools/default` 的误导提示）。
 */
import { formatImportConfigPaths } from '../routes/agent-center/app-mcp-service/components/add-mcp-half-modal/add-mcp-half-modal.utils';

describe('mcp import config paths display', () => {
  it('重复路径只展示一次（保序）', () => {
    expect(formatImportConfigPaths('/env/API_KEY,/env/API_KEY,/headers/X-Token')).toBe(
      '/env/API_KEY\n/headers/X-Token',
    );
  });

  it('过滤 /tools/ 前缀的审计路径（#1785 实测 5 条重复 /tools/default）', () => {
    expect(
      formatImportConfigPaths(
        '/tools/default,/tools/default,/tools/default,/tools/default,/tools/default',
      ),
    ).toBe('');
  });

  it('真实待补配路径保留且逐项 trim', () => {
    expect(formatImportConfigPaths(' /env/API_KEY , /headers/Authorization ')).toBe(
      '/env/API_KEY\n/headers/Authorization',
    );
  });

  it('混合审计与真实路径时只保留真实路径', () => {
    expect(formatImportConfigPaths('/tools/0/default,/server_config/mcpServers/s/env/API_KEY')).toBe(
      '/server_config/mcpServers/s/env/API_KEY',
    );
  });

  it('null / undefined / 空串返回空串', () => {
    expect(formatImportConfigPaths(null)).toBe('');
    expect(formatImportConfigPaths(undefined)).toBe('');
    expect(formatImportConfigPaths('')).toBe('');
  });
});
