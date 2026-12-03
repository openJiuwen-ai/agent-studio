import { CommonModule } from '@angular/common';
import { Component, DestroyRef, ElementRef, inject, ViewChild } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { FormsModule } from '@angular/forms';
import { Router } from '@angular/router';
import { I18NEXT_NAMESPACE } from 'angular-i18next';
import { I18nNamespace } from '@i18n';
import { finalize, fromEvent, sampleTime, Subscription, tap } from 'rxjs';
import { NzButtonModule } from 'ng-zorro-antd/button';
import { NzTagModule } from 'ng-zorro-antd/tag';
import { NzTabsModule } from 'ng-zorro-antd/tabs';
import { NzEmptyModule } from 'ng-zorro-antd/empty';
import { NzIconModule } from 'ng-zorro-antd/icon';
import { NzSpinModule } from 'ng-zorro-antd/spin';
import { NzInputModule } from 'ng-zorro-antd/input';
import { NzSelectModule } from 'ng-zorro-antd/select';
import { NzModalService } from 'ng-zorro-antd/modal';
import { SkillApi } from '@agentcore/api/skill.api';
import { PublishAssetModalComponent } from '@routes/agent-center/component-library/shelf-modal/publish-asset-modal.component';
import { I18N_NAMESPACE } from '@agentcore/constants/common';
import { SKILL_RESOURCE_TYPE_CONFIG, SkillDetail, SkillDetailFromPage, SkillResourceType } from '@agentcore/constants/skill.model';
import { i18nProviderValue, I18nService } from '@agentcore/core/i18n.service';
import { I18nPipe } from '@agentcore/shared/pipes/i18n.pipe';
import { SpaceTeamManagementService } from '@services/space-team-management.service';
import { ContextService } from '@services/context.service';
import { PromptService } from '@services/prompt.service';
import { AssertSquareTagType } from '@routes/agent-center/app-agent/common-logic-agent';
import { CommonUtils } from 'src/utils/common.util';
import { DeleteRefsModalComponent } from '@routes/datasource-management/components/delete-refs-modal/delete-refs-modal.component';
import { IPage } from '@routes/agent-center/types/common.types';
import { MessageComponent } from '@shared/services/cfdata.service';
import { decideUnpublishAction } from './unpublish-action.util';

@Component({
  selector: 'skill-market',
  templateUrl: './skill-market.component.html',
  styleUrls: ['./skill-market.component.less'],
  standalone: true,
  imports: [
    NzIconModule,
    NzEmptyModule,
    NzTabsModule,
    NzInputModule,
    NzButtonModule,
    NzTagModule,
    NzSpinModule,
    NzSelectModule,
    CommonModule,
    FormsModule,
    I18nPipe,
  ],
  providers: [
    I18nService,
    {
      provide: I18NEXT_NAMESPACE,
      useValue: i18nProviderValue([I18N_NAMESPACE.Skill]),
    },
  ],
})
export class SkillMarketComponent {
  cardHovered = '';
  @ViewChild('scrollContainer') scrollContainer: ElementRef;
  resourceConfig = SKILL_RESOURCE_TYPE_CONFIG;
  // 分类由后端 t_pe_industry（library_type='skill'）下发，前端不硬编码 ID（#1731）；
  // tabs 动态构建：初始仅"全部"，ngAfterViewInit 拉取后端分类追加；skillTagMap 供卡片 tagId→name 展示
  tabs: { id: string; title: string; active?: boolean }[] = [
    {
      id: SkillResourceType.ALL,
      title: this._i18n.transform(SKILL_RESOURCE_TYPE_CONFIG.all.i18key),
      active: true,
    },
  ];

  selectedTab = this.tabs.find(e => e.active) ?? this.tabs[0];
  // 后端分类 id→分类对象（卡片展示用，替代硬编码 resourceConfig[tagId] 查不到的问题）
  skillTagMap: Record<string, AssertSquareTagType> = {};
  tags: Array<{ label: string; value: string }> = [];
  searchValue = '';
  cards: SkillDetail[] = [];
  loading = false;
  destroyRef = inject(DestroyRef);
  filter: Record<string, any> = {};
  hasFilter = false;
  loadSub: Subscription;
  total = 0;
  public activeTabIndex = 0;
  public canPublish = true;
  constructor(
    private _router: Router,
    private _skillApi: SkillApi,
    private _i18n: I18nService,
    private nzModal: NzModalService,
    private spaceTeamManagementService: SpaceTeamManagementService,
    private ctxServ: ContextService,
    private promptService: PromptService
  ) {}

  openPublishModal(): void {
    this.nzModal.create({
      nzContent: PublishAssetModalComponent,
      nzWidth: 560,
      nzTitle: this._i18n.transform('plaza_onshelf'),
      nzFooter: null,
      nzData: {
        assetType: 'skill',
        onPublished: () => {
          // 上架成功后清空列表重载首页（loadMore 为滚动分页，直接调用会按旧 offset 追加，新条目在第一页不会出现）
          this.cards = [];
          this.total = 0;
          this.loadMore();
        },
      },
    });
  }

  unpublishSkill(card: SkillDetail): void {
    // 下架前查引用：存量引用会因下架失效，引用确认让用户知情（方案 B，#1733）
    // 用 queryReferenceForUnpublish（无 catchError 兜底）：查询失败时 error 透传 → 阻断下架，不静默放行
    this._skillApi
      .queryReferenceForUnpublish(card.skillId, 0, 10, true)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (res: any) => this.handleUnpublishAction(card, decideUnpublishAction(res, null), res?.relations || [], res?.count || 0),
        // 查询失败阻断：弹"引用检查失败"提示，不弹确认弹窗（不静默下架）
        error: () => this.handleUnpublishAction(card, decideUnpublishAction(null, true), [], 0),
      });
  }

  private handleUnpublishAction(card: SkillDetail, action: 'blocked-error' | 'blocked-inconsistent' | 'confirm' | 'refs-modal', relations: any[], count: number): void {
    if (action === 'blocked-error') {
      // 查询失败/响应异常：可重试，弹"引用检查失败,请重试"
      MessageComponent.showError(this._i18n.transform('plaza_offshelf_reference_check_failed', { ns: I18nNamespace.AGENT_CENTER }));
      return;
    }
    if (action === 'blocked-inconsistent') {
      // 查询成功但 count 与 relations 不一致（重试必然复现）：弹"引用数据异常,请联系管理员"
      MessageComponent.showError(this._i18n.transform('plaza_offshelf_reference_inconsistent', { ns: I18nNamespace.AGENT_CENTER }));
      return;
    }
    if (action === 'refs-modal') {
      this.openRefsModal(card, relations, count);
      return;
    }
    // confirm：通用确认
    this.nzModal.confirm({
      nzTitle: this._i18n.transform('plaza_offshelf_confirm', { ns: I18nNamespace.AGENT_CENTER }),
      nzOkText: this._i18n.transform('plaza_offshelf', { ns: I18nNamespace.AGENT_CENTER }),
      nzCancelText: this._i18n.transform('cancel', { ns: I18nNamespace.COMMON }),
      nzOkDanger: true,
      nzOnOk: () => {
        this.doUnpublishSkill(card);
      },
    });
  }

  private openRefsModal(card: SkillDetail, relations: any[], count: number): void {
    const agentCenterNs = { ns: I18nNamespace.AGENT_CENTER };
    const modal = this.nzModal.create({
      nzContent: DeleteRefsModalComponent,
      nzWidth: '800px',
    });
    const instance = modal.getContentComponent();
    instance.title = this._i18n.transform('plaza_offshelf', agentCenterNs);
    instance.alertText = this._i18n.transform('plaza_offshelf_referenced_alert', agentCenterNs);
    instance.srcData = { data: relations, state: undefined };
    instance.totalNumber = count;
    instance.secondConfirmConfig = { supportQuickInput: true, label: this._i18n.transform('plaza_offshelf', agentCenterNs) };
    instance.confirm.subscribe(() => {
      this.doUnpublishSkill(card);
    });
    instance.pageInfo.subscribe((info: IPage) => {
        this._skillApi
          .queryReferenceForUnpublish(card.skillId, (info.offset - 1) * info.limit, info.limit, true)
          .pipe(takeUntilDestroyed(this.destroyRef))
          .subscribe({
            next: res1 => {
              // 翻页响应复用 decideUnpublishAction 校验：count>0 但 relations 空（越界/数据变化）/
              // 翻页响应校验：非 refs-modal 时关闭弹窗阻断（不清空 srcData：置空会被 onConfirm 在 data.length=0 时跳过 DELETE 放行）
              const pageAction = decideUnpublishAction(res1, null);
              if (pageAction !== 'refs-modal') {
                modal.destroy();
                const msgKey = pageAction === 'blocked-inconsistent'
                  ? 'plaza_offshelf_reference_inconsistent'
                  : 'plaza_offshelf_references_query_failed';
                MessageComponent.showError(this._i18n.transform(msgKey, agentCenterNs));
                return;
              }
              instance.srcData = {
                data: (res1 && res1.relations) || [],
                state: { searched: false, sorted: false, paginated: true },
              };
              instance.totalNumber = (res1 && res1.count) || 0;
            },
            // 翻页查询失败：关闭弹窗 + 弹"引用列表查询失败"提示（阻断，不清空 srcData：
            // 清空后 DeleteRefsModalComponent.onConfirm 在 data.length=0 时跳过 DELETE 校验直接放行）
            error: () => {
              modal.destroy();
              MessageComponent.showError(this._i18n.transform('plaza_offshelf_references_query_failed', agentCenterNs));
            },
          });
      });
  }

  private doUnpublishSkill(card: SkillDetail): void {
    this._skillApi
      .unpublishSkill(card.skillId, { showFailMessage: false })
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: () => {
          this.cards = [];
          this.loadMore();
        },
        // 下架失败：弹失败提示（showFailMessage:false 不弹框架默认 toast，避免双重提示；
        // 确认弹窗已关闭，用户需知道下架未成功，不静默吞错）
        error: () => MessageComponent.showError(this._i18n.transform('plaza_offshelf_failed', { ns: I18nNamespace.AGENT_CENTER })),
      });
  }

  ngAfterViewInit() {
    this.watchLatest();
    this.loadMore();
    this.checkPublishPermission();
    this.loadSkillTags();
  }

  /**
   * 从后端拉取 Skill 分类（t_pe_industry, library_type='skill'），动态追加筛选 tab + 填充 tagId→分类映射。
   * #1731：前端不硬编码分类 ID；上架写入与筛选查询同源（同一套后端分类 id）。
   */
  private loadSkillTags(): void {
    this.promptService
      ?.getAssertTagAsync({ library_type: 'skill' })
      .then((res: AssertSquareTagType[]) => {
        (res || []).forEach(tag => {
          this.tabs.push({ id: tag.id, title: this.tagName(tag) });
          this.skillTagMap[tag.id] = tag;
        });
      })
      .catch(() => {});
  }

  /** 按当前语言取分类名（#1731 巡检2：对齐 plugin-market:320 isZH 口径，name_en 缺失兜底 name） */
  private tagName(tag: AssertSquareTagType | undefined): string {
    if (!tag) {
      return '';
    }
    return this.isZH() ? tag.name : (tag.name_en || tag.name);
  }

  /** 卡片 tagId → 分类名（skillTagMap 存对象，按语言取 name/name_en） */
  tagNameById(tagId: string | undefined): string {
    if (!tagId) {
      return '';
    }
    return this.tagName(this.skillTagMap[tagId]);
  }

  isZH(): boolean {
    return CommonUtils.getLanguage() === 'zh-cn';
  }

  async checkPublishPermission() {
    try {
      const res = await this.spaceTeamManagementService.getWorkspaceDetial(this.ctxServ.currentWorkspaceId);
      if (res?.type === 'TEAM' && res?.role && res.role !== 'OWNER' && res.role !== 'ADMIN') {
        this.canPublish = false;
      }
    } catch {
      this.canPublish = false;
    }
  }

  onActiveChange(index: number): void {
    const tab = this.tabs[index];
    this.selectedTab = this.tabs.find(e => e.id === tab.id);
    this.refresh();
  }

  loadMore() {
    if (this.cards.length === 0 || this.cards.length < this.total) {
      this.loading = true;
      this.loadSub && this.loadSub?.unsubscribe();
      this.loadSub = this._skillApi
        .queryResourceSkill({
          offset: this.cards.length,
          limit: 100,
          tagId: this.selectedTab?.id === SkillResourceType.ALL ? undefined : this.selectedTab?.id,
          name: this.filter?.name,
          description: this.filter?.description,
        })
        .pipe(
          tap(res => {
            this.total = res.total;
            this.cards = this.cards.concat(res.items);
          }),
          finalize(() => {
            this.loading = false;
          }),
          takeUntilDestroyed(this.destroyRef)
        )
        .subscribe();
    }
  }

  watchLatest() {
    fromEvent(this.scrollContainer.nativeElement, 'scroll')
      .pipe(sampleTime(100), takeUntilDestroyed(this.destroyRef))
      .subscribe((event: any) => {
        this.checkScroll(event.target);
      });
  }

  getTitleLabel() {
    return this.cards.length
      ? this._i18n.transform('skill.resource.title.count', { title: this.selectedTab.title, count: this.cards.length })
      : this.selectedTab.title;
  }

  onClear() {
    this.searchValue = '';
    this.filter = {};
    this.hasFilter = false;
    this.refresh();
  }

  onNgModelChange(e) {
    this.filter = {};
    if (this.searchValue) {
      this.filter.name = this.searchValue;
    }
    this.hasFilter = Object.keys(this.filter).length > 0;
    this.refresh();
  }

  gotoDetail(card) {
    this._router.navigate(['/home/skill/detail'], {
      queryParams: {
        from: SkillDetailFromPage.RESOURCE,
        id: card.skillId,
      },
    });
  }

  refresh() {
    this.cards = [];
    this.loadMore();
  }

  private checkScroll(target: HTMLElement) {
    // 关键公式：可视高度 + 滚动距离 >= 实际内容总高度
    const threshold = 50; // 预留 50px 缓冲区，提前加载
    const isAtBottom = target.scrollTop + target.clientHeight >= target.scrollHeight - threshold;
    if (isAtBottom) {
      this.loadMore();
    }
  }
}
