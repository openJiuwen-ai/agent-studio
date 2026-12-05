/* eslint-disable eslint-comments/disable-enable-pair */
/* eslint-disable import/no-cycle */
import {ChangeDetectorRef, Component, ElementRef, Input, SimpleChanges} from '@angular/core';
import { I18NEXT_NAMESPACE, I18NextEagerPipe } from 'angular-i18next';
import { I18nNamespace } from '@i18n';
import type { IRemoteAgentNode } from '../../node.type';
import { AppFlowService } from '../../app-flow.service';
import { NodeService } from '../../node.service';
import { WORKFLOW_SVGS } from '../../flow.const';
import { NodeBaseComponent } from '../base/node-base.component';
import { NodeDependencies } from '../modules';
import { HttpService } from '@services/http.service';
import { takeUntil } from 'rxjs';
import { FlowUtils } from '../../utils/flow-utils';

@Component({
  selector: 'meta-remote-agent-node',
  templateUrl: './remote-agent-node.component.html',
  styleUrls: ['../common-styles.less', './remote-agent-node.component.less'],
  standalone: true,
  imports: [NodeDependencies],
  providers: [
    {
      provide: I18NEXT_NAMESPACE,
      useValue: [I18nNamespace.AGENT_CENTER],
    },
  ],
})
export class RemoteAgentNodeComponent extends NodeBaseComponent {
  @Input('nodeInfo') nodeInfo: IRemoteAgentNode;

  public codeImgUrl = WORKFLOW_SVGS.RemoteAgent;

  public workspaceId = '';

  constructor(
    private readonly i18n: I18NextEagerPipe,
    protected override appFlowServ: AppFlowService,
    protected override nodeServ: NodeService,
    protected override cdr: ChangeDetectorRef,
    protected override elementRef: ElementRef<HTMLDivElement>,
    private readonly http: HttpService,
  ) {
    super(nodeServ, appFlowServ, cdr, elementRef);
  }

  override ngOnInit(): void {
    this.codeImgUrl = WORKFLOW_SVGS.RemoteAgent;
    this.workspaceId = this.http.getWorkspaceId();
    this.setNodeBase(this.nodeInfo);
    super.ngOnInit();
    this.appFlowServ.nodeRefChange$().pipe(takeUntil(this.destroy$)).subscribe((data: any) => {
      FlowUtils.handelNodeRefChange(data, this.nodeInfo?.inputs);
    });
  }

  override ngOnChanges(changes: SimpleChanges){
    super.ngOnChanges(changes);
  }

  override onClickAction(action: any) {
    this.appFlowServ.setNodeAction({
      type: action.id,
      id: this.nodeBase.id,
    });
  }

  delNode(e: Event) {
    e.stopPropagation();
    this.appFlowServ.setNodeAction({
      type: 'delete',
      id: this.nodeBase.id,
    });
  }

  get addressingModeLabel(): string {
    if (this.nodeInfo.configs?.addressing_mode === 'rdc_card') {
      return this.i18n.transform('remote_agent_rdc_card');
    }
    return this.i18n.transform('remote_agent_direct');
  }

  override actions: { id: string; label: string }[] = [
    {
      id: 'update',
      label: this.i18n.transform('rename'),
    },
    {
      id: 'copy',
      label: this.i18n.transform('copy'),
    },
    {
      id: 'delete',
      label: this.i18n.transform('delete'),
    },
  ];
}
