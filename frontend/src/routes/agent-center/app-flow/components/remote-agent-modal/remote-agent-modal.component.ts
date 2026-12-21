import {
  Component,
  EventEmitter,
  Input,
  OnInit,
  Output,
  ViewChild,
  ChangeDetectorRef,
} from '@angular/core';
import { NgForm } from '@angular/forms';
import { I18nNamespace } from '@i18n';
import { MODULES } from '@shared/modules';
import { CommonValidation } from '@shared/validation/commonValidation';
import { I18NEXT_NAMESPACE, I18NextEagerPipe } from 'angular-i18next';
import { AppFlowService } from '../../app-flow.service';
import {
  WORKFLOW_SVGS,
  getInitOutputParamConfig,
  getOutputParamTypes,
} from '../../flow.const';
import { NodeService } from '../../node.service';
import type { IRemoteAgentNode, IParamRef, IWorkflowField } from '../../node.type';
import { AccBlockComponent } from '../acc-block/acc-block.component';
import { ModalBaseComponent } from '../base/modal-base.component';
import { NodeUtils } from '../utils';
import { ReadonlyParamsTreeComponent } from '../readonly-params/readonly-params-tree.component';
import { HttpService } from '@services/http.service';
import { ContextService } from '@services/context.service';
import { EditNameComponent } from '../edit-name/edit-name.component';
import { NodeDescriptionComponent } from '../node-description/node-description.component';
import { InputTreeSelect } from '../input-tree-select/input-tree-select';
import { NzSelectModule } from 'ng-zorro-antd/select';
import { ExceptionHandlingComponent } from '../exception-handling/exception-handling.component';

@Component({
  selector: 'meta-remote-agent-modal',
  templateUrl: './remote-agent-modal.component.html',
  styleUrls: ['./remote-agent-modal.component.less', '../common-styles.less'],
  standalone: true,
  imports: [
    MODULES,
    AccBlockComponent,
    ReadonlyParamsTreeComponent,
    EditNameComponent,
    NodeDescriptionComponent,
    InputTreeSelect,
    NzSelectModule,
    ExceptionHandlingComponent,
  ],
  providers: [
    {
      provide: I18NEXT_NAMESPACE,
      useValue: [I18nNamespace.AGENT_CENTER],
    },
  ],
})
export class RemoteAgentModalComponent extends ModalBaseComponent implements OnInit {
  // RemoteAgent modal — editable output params
  @Input('names') names: string[];

  @Input('nodeInfo') nodeInfo: IRemoteAgentNode;

  @Output('confirm') confirm = new EventEmitter<any>();

  @ViewChild('inputForm') inputForm: NgForm;

  @ViewChild('exceptionHandling') exceptionHandling: ExceptionHandlingComponent;

  public icon = WORKFLOW_SVGS.RemoteAgent;

  public originalName = '';

  public inputParams: IWorkflowField[] = [];

  public outputParams: IWorkflowField[] = [];

  public nameRefOptions: IParamRef[] = [];

  public validationRules = [];

  public validation: any = {
    type: 'change',
  };

  public isValidated = false;

  workspaceId = '';

  updateTimeout: any = null;

  public addressingModeOptions = [
    { label: '', value: 'direct' },
    { label: '', value: 'rdc_card' },
  ];

  public authTypeOptions = [
    { label: 'None', value: 'none' },
    { label: 'API Key', value: 'api_key' },
    { label: 'Bearer', value: 'bearer' },
  ];

  public sessionStrategyOptions = [
    { label: '', value: 'follow_lowcode' },
    { label: '', value: 'always_new' },
  ];

  public versionStrategyOptions = [
    { label: '', value: 'follow_registration' },
    { label: '', value: 'fixed_label' },
  ];

  public outputDataTypes = getOutputParamTypes();

  public inputSourceOptions = [
    { label: this.i18n.transform('ref'), value: 'ref' },
    { label: this.i18n.transform('literal'), value: 'literal' },
  ];

  public override paramNameMaxLen = 50;

  public agentDirectoryList: any[] = [];

  public rdcAvailable = true;

  public isTestingConnection = false;

  public testConnectionResult: string = '';

  public testConnectionSuccess: boolean | null = null;

  constructor(
    private readonly i18n: I18NextEagerPipe,
    protected override nodeServ: NodeService,
    protected override appFlowServ: AppFlowService,
    private readonly http: HttpService,
    private readonly ctxServ: ContextService,
    private cdr: ChangeDetectorRef,
  ) {
    super(nodeServ, appFlowServ);
  }

  getType = NodeUtils.getFieldTypeView;

  public override ngOnInit() {
    this.workspaceId = this.http.getWorkspaceId();
    this.icon = WORKFLOW_SVGS.RemoteAgent;
    this.setNodeBase(this.nodeInfo);
    this.normalizeConfigs();
    this.initOriginalName();
    this.initOptions();
    super.ngOnInit();

    this.validationRules.push(CommonValidation.nameUniquenessVerify(this.names, this.i18n.transform('name_uniqueness'), this.nodeInfo.name));
    this.outputParams = this.nodeInfo.outputs || [];
    if (this.outputParams.length === 0) {
      this.outputParams = [{ ...getInitOutputParamConfig(), name: 'result' } as any];
    }
    this.inputParams = this.nodeInfo.inputs || [];

    this.registerNodeUpdateHander();

    if (this.nodeInfo.configs?.addressing_mode === 'rdc_card') {
      this.loadAgentDirectory();
    }
  }

  /**
   * 补齐 direct / rdc_card / auth 子配置，避免导入或粘贴的节点缺少子对象时模板双向绑定报错
   */
  private normalizeConfigs() {
    const configs = this.nodeInfo.configs;
    configs.direct = { endpoint: '', auth: { type: 'none', credential_ref: '' }, ...(configs.direct || {}) };
    configs.direct.auth = { type: 'none', credential_ref: '', ...(configs.direct.auth || {}) };
    configs.rdc_card = { agent_id: '', version_strategy: 'follow_registration', ...(configs.rdc_card || {}) };
    // 固定版本标签本期不生效（选项已禁用），存量配置归一为跟随注册
    if (configs.rdc_card.version_strategy !== 'follow_registration') {
      configs.rdc_card.version_strategy = 'follow_registration';
    }
  }

  ngAfterViewInit(): void {
    if (this.appFlowServ.testRunVerificationError) {
      setTimeout(() => {
        this.validateNode();
      });
    }
  }

  registerNodeUpdateHander() {
    const parentNode = this?.getParentNodeInfo(this.appFlowServ.getGraph());
    if (parentNode) {
      this.getLoopInnerNodeRefs(parentNode)?.subscribe(info => {
        this.onRefUpdate(info);
      });
    } else {
      this.getSelfRefs().subscribe(info => {
        this.onRefUpdate(info);
      });
    }
  }

  private initOptions() {
    this.addressingModeOptions = [
      { label: this.i18n.transform('remote_agent_direct'), value: 'direct' },
      { label: this.i18n.transform('remote_agent_rdc_card'), value: 'rdc_card' },
    ];
    this.sessionStrategyOptions = [
      { label: this.i18n.transform('remote_agent_session_follow_lowcode'), value: 'follow_lowcode' },
      { label: this.i18n.transform('remote_agent_session_always_new'), value: 'always_new' },
    ];
    this.versionStrategyOptions = [
      { label: this.i18n.transform('remote_agent_version_follow_registration'), value: 'follow_registration' },
      { label: this.i18n.transform('remote_agent_version_fixed_label'), value: 'fixed_label' },
    ];
  }

  initOriginalName() {
    this.originalName = `${this.i18n.transform('original_name')}${this.nodeInfo.name}`;
  }

  override onClickAction(action: any) {
    this.appFlowServ.setNodeAction({
      type: action.id,
      id: this.nodeBase.id,
    });
  }

  public onRefUpdate(info: IParamRef[]) {
    this.nameRefOptions = info;
    if (this.isInit) {
      this.inputParams = NodeUtils.initInputs(this.nodeInfo.inputs, this.nameRefOptions);
    } else {
      NodeUtils.reSelectRefsWithNewOps(this.inputParams, this.nameRefOptions);
    }
    this.isInit = false;
    this.cdr.detectChanges();
  }

  validateNode() {
    this.isValidated = true;
  }

  dismiss(): void {}

  onAddressingModeChange(mode: 'direct' | 'rdc_card') {
    this.nodeInfo.configs.addressing_mode = mode;
    if (mode === 'rdc_card') {
      if (!this.nodeInfo.configs.rdc_card) {
        this.nodeInfo.configs.rdc_card = {
          agent_id: '',
          version_strategy: 'follow_registration',
        };
      }
      this.loadAgentDirectory();
    } else if (mode === 'direct') {
      if (!this.nodeInfo.configs.direct) {
        this.nodeInfo.configs.direct = { endpoint: '', auth: { type: 'none' } };
      }
    }
    this.onSave();
  }

  /**
   * 组件是否已销毁。BaseComponent 在 ngOnDestroy 中调用 destroy$.complete()，
   * Subject.complete() 只置 isStopped 不置 closed，因此两者都要判断
   */
  private get isDestroyed(): boolean {
    return this.destroy$.isStopped || this.destroy$.closed;
  }

  loadAgentDirectory() {
    const url = `${this.ctxServ.baseUrl}/remote-agents/directory`;
    this.http.getAsync({
      url,
      query: { workspace_id: this.workspaceId },
    }).then((res: any) => {
      if (this.isDestroyed) {
        return;
      }
      const list = res?.agents || res?.data || [];
      this.agentDirectoryList = list.map((item: any) => ({
        label: item.name || item.agent_name || item.id,
        value: item.agent_id || item.id,
        ...item,
      }));
      this.rdcAvailable = res?.rdc_available !== false;
      this.cdr.detectChanges();
    }).catch(() => {
      if (this.isDestroyed) {
        return;
      }
      this.rdcAvailable = false;
      this.agentDirectoryList = [];
      this.cdr.detectChanges();
    });
  }

  onAgentSelect(agentId: string) {
    if (!this.nodeInfo.configs.rdc_card) {
      this.nodeInfo.configs.rdc_card = {
        agent_id: agentId,
        version_strategy: 'follow_registration',
      };
    } else {
      this.nodeInfo.configs.rdc_card.agent_id = agentId;
    }
    this.onSave();
  }

  onVersionStrategyChange(strategy: 'follow_registration' | 'fixed_label') {
    if (!this.nodeInfo.configs.rdc_card) {
      this.nodeInfo.configs.rdc_card = {
        agent_id: '',
        version_strategy: strategy,
      };
    } else {
      this.nodeInfo.configs.rdc_card.version_strategy = strategy;
    }
    if (strategy === 'fixed_label' && !this.nodeInfo.configs.rdc_card.version_label) {
      this.nodeInfo.configs.rdc_card.version_label = '';
    }
    this.onSave();
  }

  onAuthTypeChange(type: 'none' | 'api_key' | 'bearer') {
    if (!this.nodeInfo.configs.direct) {
      this.nodeInfo.configs.direct = { endpoint: '', auth: { type: 'none' } };
    }
    this.nodeInfo.configs.direct.auth = { type, credential_ref: type === 'none' ? undefined : '' };
    this.onSave();
  }

  testConnection() {
    if (this.isTestingConnection) {
      return;
    }
    this.isTestingConnection = true;
    this.testConnectionResult = '';
    this.testConnectionSuccess = null;

    const configs = this.nodeInfo.configs;
    // 与后端 RemoteAgentTestConnectionReq 契约保持一致：配置按 direct / rdc_card 嵌套传递
    const payload: any = {
      addressing_mode: configs.addressing_mode,
    };
    if (configs.addressing_mode === 'direct') {
      payload.direct = configs.direct
        ? { endpoint: configs.direct.endpoint, auth: configs.direct.auth }
        : null;
    } else if (configs.addressing_mode === 'rdc_card') {
      payload.rdc_card = configs.rdc_card
        ? {
            agent_id: configs.rdc_card.agent_id,
            version_strategy: configs.rdc_card.version_strategy,
            version_label: configs.rdc_card.version_label,
          }
        : null;
    }

    const url = `${this.ctxServ.baseUrl}/remote-agents/test-connection`;
    this.http.postAsync({
      url,
      query: { workspace_id: this.workspaceId },
      params: payload,
    }).then((res: any) => {
      if (this.isDestroyed) {
        return;
      }
      // 后端对业务失败也返回 HTTP 200，必须按 success 字段区分结果
      this.testConnectionSuccess = res?.success === true;
      // 直连选择 api_key / bearer 时服务端只验证可达性（凭证在运行时从全局变量解析），提示用户本次未校验凭证
      this.testConnectionResult = !this.testConnectionSuccess
        ? `${this.i18n.transform('remote_agent_test_connection_failed')}${res?.reason ? ` (${res.reason})` : ''}`
        : res?.auth_verified === false
          ? this.i18n.transform('remote_agent_test_connection_auth_skipped')
          : this.i18n.transform('remote_agent_test_connection_success');
      this.isTestingConnection = false;
      this.cdr.detectChanges();
    }).catch((err: any) => {
      if (this.isDestroyed) {
        return;
      }
      this.testConnectionSuccess = false;
      this.testConnectionResult = err?.error?.message || err?.message || this.i18n.transform('remote_agent_test_connection_failed');
      this.isTestingConnection = false;
      this.cdr.detectChanges();
    });
  }

  addOutputParam() {
    this.outputParams.push({
      ...getInitOutputParamConfig(),
    } as any);
    this.outputParams = [...this.outputParams];
    this.onSave();
  }

  deleteOutputParam(index: number) {
    if (this.outputParams.length > 1) {
      this.outputParams.splice(index, 1);
      this.outputParams = [...this.outputParams];
      this.onSave();
    }
  }

  onOutputParamTypeChange(param: any) {
    this.onSave();
  }

  onInputValueTypeChange(param: any) {
    if (param.value?.type === 'ref') {
      param.value.content = { ref_node_id: '', ref_var_name: '', source: '' };
    } else {
      param.value.content = '';
    }
    this.onSave();
  }

  handelSave() {
    if (this.tagCompareNoChange()) {
      return;
    }

    // 超时被清空或填入非正数时回退为运行时默认值 60s，避免把 null/非法值存入工作流
    if (!(Number(this.nodeInfo.configs.timeout) > 0)) {
      this.nodeInfo.configs.timeout = 60;
    }

    this.appFlowServ.setNodeSaveMonitor({
      nodeData: {
        ...this.nodeInfo,
        inputs: NodeUtils.getDtoInputs(this.inputParams),
        outputs: this.outputParams,
        configs: {
          ...this.nodeInfo.configs,
        },
      },
    });
    if (this.updateTimeout) {
      clearTimeout(this.updateTimeout);
      this.updateTimeout = null;
    }
    this.updateTimeout = setTimeout(() => {
      this.updateChangeAndInitTime();
    }, 200);
  }

  override ngOnDestroy() {
    super.ngOnDestroy();
    this.modelCloseSave();
  }

  modelCloseSave() {
    if (!this.tagCompareNoChange()) {
      this.appFlowServ.setNodeModalCloseMonitor({ id: this.nodeInfo.id });
    }
    this.handelSave();
  }

  treeSelect() {
    setTimeout(() => {
      this.onSave();
    });
  }

  onSave() {
    this.changeUpdateTime();
    if (this.appFlowServ.testRunVerificationError) {
      this.handelSave();
    }
  }
}
