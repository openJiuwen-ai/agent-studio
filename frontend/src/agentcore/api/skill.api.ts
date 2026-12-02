import { Injectable } from '@angular/core';

import { catchError, map, Observable, of } from 'rxjs';

import { ServiceId } from '@agentcore/constants/request';
import { SkillDetailRes, SkillListRes, SkillVersionDetail, SkillVersionListRes } from '@agentcore/constants/skill.model';
import { customPropTransfer } from '@agentcore/shared/decorators/prop';
import { MessageConfig } from '@agentcore/types/request';

import { JiuwenBaseApi } from './jiuwen-base.api';

@Injectable({
  providedIn: 'root',
})
export class SkillApi extends JiuwenBaseApi {
  override serviceId = (window as any).iamTargetId || ServiceId.JIUWEN;
  prefix = '/v1/{projectId}/agent-manager/skills';

  importSkill(params: FormData): Observable<any> {
    return this.request.post({
      url: `${this.prefix}/import`,
      query: {
        workspace_id: this.request.getWorkspaceId(),
      },
      body: params,
    } as any);
  }

  deleteSkill(skillId: string) {
    return this.request.delete({
      url: `${this.prefix}/${skillId}`,
      query: {
        workspace_id: this.request.getWorkspaceId(),
      },
    } as any);
  }

  /**
   * 上架 Skill 到资产广场（平台精选，跨租户可见）
   */
  publishSkill(skillId: string, tagId?: string) {
    return this.request.post({
      url: `${this.prefix}/${skillId}/on-shelf`,
      query: {
        workspace_id: this.request.getWorkspaceId(),
      },
      body: {
        ...(tagId ? { tag_id: tagId } : {}),
      },
    } as any);
  }

  /**
   * 将 Skill 从资产广场下架
   */
  unpublishSkill(skillId: string) {
    return this.request.post({
      url: `${this.prefix}/${skillId}/off-shelf`,
      query: {
        workspace_id: this.request.getWorkspaceId(),
      },
    } as any);
  }

  exportSkillVersion(skillId: string) {
    return this.request.post({
      url: `${this.prefix}/${skillId}/export`,
      query: {
        workspace_id: this.request.getWorkspaceId(),
      },
    } as any);
  }

  querySkillList(params = {}): Observable<any> {
    return this.request.get({
      url: `${this.prefix}`,
      params,
    } as any);
  }

  querySkillVersionList(skillId: string, offset: number, limit: number) {
    return this.request
      .get({
        url: `${this.prefix}/${skillId}/versions`,
        query: {
          offset,
          limit,
        },
      } as any)
      .pipe(
        catchError(() => of({})),
        map(res => customPropTransfer(res, SkillVersionListRes))
      );
  }

  querySkillDetail(skillId: string, messageConfig?: MessageConfig) {
    return this.request
      .get(
        {
          url: `${this.prefix}/${skillId}`,
        } as any,
        messageConfig
      )
      .pipe(map(res => customPropTransfer(res, SkillDetailRes).skillInfo));
  }

  /**
   * 流式下载 Skill 制品包内容（zip 字节流）。
   *
   * <p>请求同源后端接口，由后端代理读取 OBS 中的 zip 并流式返回，
   * 避免前端跨域直接请求 OBS 签名 URL（CORS 问题）。
   * 走 RequestService 框架以自动替换 {projectId}/{workspaceId} 占位符。</p>
   */
  getSkillPackageContent(skillId: string): Observable<ArrayBuffer> {
    return this.request.get({
      url: `${this.prefix}/${skillId}/package-content`,
      query: {
        workspace_id: this.request.getWorkspaceId(),
      },
      dataType: 'arraybuffer',
    } as any);
  }

  queryReference(skillId: string, offset = 0, limit = 100, messageConfig?: MessageConfig, crossSpaceOnly = false) {
    return this.request
      .get({
        url: this.isHc() ? `/v1/studio/resources/${skillId}/referenced-by` : `/v1/{projectId}/agent-manager/relation/resources/${skillId}`,
        params: {
          offset,
          limit,
          resource_type: 'skill',
          // 下架前统计仅看跨空间且未被共享覆盖的引用（#1733 测试反馈）；删除前统计仍用全量口径
          ...(crossSpaceOnly && { cross_space_only: true }),
        },
      } as any, messageConfig)
      .pipe(catchError(() => of({ relations: [] })));
  }

  /**
   * 下架前引用查询专用（#1733 评审反馈）：与 queryReference 同 URL/参数，但
   * 1) 不加 catchError 兜底——查询失败时 error 透传，由调用方阻断下架（不静默放行）；
   * 2) workspace_id 走 JiuwenBaseApi.baseQuery 的 {workspaceId} 占位符，由框架替换为 getWorkspaceId()
   *    （下架方=属主，值等价）。BaseApi proxy 的 baseQuery 合并在 params 后，会覆盖 params 显式传的
   *    workspace_id，且 getUrl 在 config.query 存在时忽略 config.params，故无法在 params/query 显式传
   *    workspace_id 使其生效；真正"显式固定 ownerWorkspaceId"需后端从请求上下文取（方案 A 范围）。
   * 3) showFailMessage:false 作为 request.get 第 2 参数 msgConf（不被默认 true 覆盖），不弹 fail toast。
   * 删除前/引用半模态仍用 queryReference（保留 catchError 静默返空语义）。
   */
  queryReferenceForUnpublish(skillId: string, offset = 0, limit = 100, crossSpaceOnly = false): Observable<any> {
    return this.request
      .get({
        url: this.isHc() ? `/v1/studio/resources/${skillId}/referenced-by` : `/v1/{projectId}/agent-manager/relation/resources/${skillId}`,
        params: {
          offset,
          limit,
          resource_type: 'skill',
          ...(crossSpaceOnly && { cross_space_only: true }),
        },
      } as any, { showFailMessage: false });
  }

  queryResourceSkill({ offset, limit, tagId, name, description }: { offset: number; limit: number; tagId?: string; name?: string; description?: string }) {
    return this.request
      .get({
        url: this.prefix,
        params: {
          offset,
          limit,
          tag_id: tagId,
          name: name || undefined,
          description,
          published_asset: 1,
        },
      } as any)
      .pipe(map(res => customPropTransfer(res, SkillListRes)));
  }

  // 获取自动推荐的skill
  getSkillResource(params: any, agent_id: string) {
    return this.request.post({
      url: this.isHc() ? `/v1/studio/agents/${agent_id}/resources` : `/v1/{projectId}/agent-manager/agents/${agent_id}/resources?workspace_id={workspaceId}`,
      params,
    } as any);
  }
}
