import {
  Component,
  ElementRef,
  EventEmitter,
  HostListener,
  Input,
  OnDestroy,
  Output,
  SimpleChanges,
  ViewChild,
} from '@angular/core';
import { I18nNamespace } from '@i18n';
import { MODULES } from '@shared/modules';
import { I18NEXT_NAMESPACE, I18NextEagerPipe } from 'angular-i18next';
import { InlineSvgComponent } from '../inline-svg.component';
import {
  catchError,
  concatMap,
  filter,
  finalize,
  from,
  of,
  Subject,
  takeUntil,
  tap,
} from 'rxjs';
import { TextFieldModule } from '@angular/cdk/text-field';
import { UploadFileIconComponent } from '../upload-file-icon/upload-file-icon.component';
import { MessageComponent } from '@shared/services/cfdata.service';
import { v4 as uuidV4 } from 'uuid';
import { AppAgentRepoService } from '@services/agent-center/app-agent-repo.service';
import { AgentConfigService } from '@routes/agent-center/agent-config.service';
import { formatUploadSizeMb } from '@routes/agent-center/utils';
import { VoiceService } from '@services/voice.service';
import { cdnAssetUrl } from 'src/single-spa/assets-url';
import { AiAnswerListService } from '@routes/agent-center/app-agent/components/chat-item/ai-answer.component.service';
import { CommonService } from '@services/common.service';
import { HttpService } from '@services/http.service';
import { ActivatedRoute } from '@angular/router';
import type { ISingleAgentQueryResp } from '@routes/agent-center/types/my-workspace.types';
import { CommonModule } from '@angular/common';
import { NzMessageService } from 'ng-zorro-antd/message';

interface FileItem {
  type: string;
  progress: string;
  name: string;
  url: string;
  // 图片本地预览地址（blob URL），服务端 url 缺失/未返回时用于消息气泡内展示
  img?: string;
  file?: File;
  fileId?: string;
  isImage?: boolean;
  controller?: AbortController;
}

enum mapKeys {
  agentSubType = 'agentSubType',
}

export interface SendData {
  role: 'assistant' | 'user';
  content: string;
  uploadData?: FileItem[];
}

@Component({
  selector: 'meta-sender',
  templateUrl: './sender.component.html',
  styleUrls: ['./sender.component.less'],
  standalone: true,
  imports: [
    CommonModule,
    MODULES,
    InlineSvgComponent,
    TextFieldModule,
    UploadFileIconComponent,
  ],
  providers: [
    {
      provide: I18NEXT_NAMESPACE,
      useValue: [I18nNamespace.AGENT_CENTER, I18nNamespace.AGENT],
    },
    VoiceService,
  ],
})
export class SenderComponent implements OnDestroy {
  @Input() showClear = true;
  @Input() sending = false;

  @Input() disabled = false;

  @Input() maxlength = 5000;

  @Input() isShowFileUpload = true;

  @Input() userVoiceControl = true; //工作流是否开启语音交互功能

  @Input() searchEngine: any[] = []; // 搜索引擎数据

  @Input() agentType: string = ''; // 标识当前agent是否是deepresearch

  @Input() agentInfo: ISingleAgentQueryResp = {
    icon: '',
    name: '',
    description: '',
    id: '',
    agentSubType: '', // 标识当前agent是否是deepresearch
  };

  @Input() placeholder?: string = ''; //根据任务状态对话框展示不同的提示

  /**
   * 是否为图片附件生成本地预览 blob URL（img 字段）。
   * blob 需要消费方在聊天历史销毁时调用 URL.revokeObjectURL 闭环生命周期，
   * 仅在已实现释放逻辑的页面（如单智能体预览调试）开启，避免其他页面泄漏。
   */
  @Input() enableImageLocalPreview = false;

  @Input() aiDisclaimer?: string = this.i18n.transform('ai_generated_disclaimer_three');

  @Input() senderDiabledTip = '';

  @Output() clear = new EventEmitter<void>();

  @Output() send = new EventEmitter<SendData>();

  @Output() stop = new EventEmitter<void>();

  //写作模板
  @Output() fileTemplate = new EventEmitter<string>();

  //判断来自deep运行面
  @Input() isRuntime = false;

  //兼容工作流不可发送
  @Input() isDisableSender = false;

  @Input() fileInfo: any = {};

  @Output() disabledSender = new EventEmitter<boolean>();

  @ViewChild('textarea') textarea?: ElementRef<HTMLTextAreaElement>;

  @ViewChild('fileInput') fileInput: ElementRef<HTMLInputElement>;

  @ViewChild('singleInput') singleInput: ElementRef<HTMLInputElement>;

  public changeUrl = cdnAssetUrl;

  public content = '';

  public uploadData: FileItem[] = [];

  public isInput = false;

  public destroy$ = new Subject<void>();

  public showSend = false;

  public voiceEnable = false;

  public recording = false;

  public uploading = false;
  remainingTime: number;
  showConvertAudio: boolean;
  timerId: NodeJS.Timeout;

  public actions = [
    {
      icon: 'switcher',
      id: 'change',
      label: this.i18n.transform('change_template'),
    },
    {
      icon: 'delete',
      id: 'delete',
      label: this.i18n.transform('delete_template'),
    },
  ];



  public sendIconUrl = '';

  public fileAccept =
    '.docx,.doc,.pdf,.txt,.xls,.xlsx,.csv,.png,.jpg,.jpeg,.gif,.webp,.mp3,.m4a,.wav,.mp4,.mov,.webm';

  public isHttps = true;

  subscribeBtnStatus = this.commonService.getSubscribeStatus();

  type_page = '';
  public isDisabledSenderBtn: boolean = false;
  isSingleRow = true;

  public senderTip = '';

  constructor(
    protected i18n: I18NextEagerPipe,
    private appAgentServe: AppAgentRepoService,
    private configServ: AgentConfigService,
    public voiceService: VoiceService,
    private aiAnswerListService: AiAnswerListService,
    private readonly commonService: CommonService,
    private readonly http: HttpService,
    private route: ActivatedRoute,
    public message: NzMessageService,
  ) {
    this.route.queryParams.subscribe((params) => {
      this.type_page = params?.type ?? '';
    });

    this.voiceEnable = this.configServ.voiceEnable();
    this.voiceService
      .audioBlobObservable()
      .pipe(
        takeUntil(this.destroy$),
        filter((data) => !!data && data.role !== 'assistant'),
      )
      .subscribe((data) => {
        this.voiceService
          .voiceToTextPost({ data: data.base64 })
          .then((res) => {
            if (res?.message) {
              this.content += res?.message;
              this.onInput();
            }
          })
          .finally(() => {
            this.showConvertAudio = false;
          });
      });

    this.voiceService.isRecording$
      .pipe(takeUntil(this.destroy$))
      .subscribe((val) => {
        this.recording = val;
      });

      this.voiceService.stopRecord$.subscribe((val) => {
        this.stopRecording(false);
      });
  }


  ngOnInit() {
    this.isDisabledSenderBtn =
      this.searchEngine &&
      this.searchEngine.length <= 0 &&
      this.agentInfo &&
      this.agentInfo.agentSubType === 'deepresearch';
    this.disabledSender.emit(this.isDisabledSenderBtn);
  }

  ngAfterViewInit() {
    this.checkContentWidth();
  }

  ngOnChanges(changes: SimpleChanges): void {
    if (changes.fileInfo) {
      this.fileInfo = changes.fileInfo.currentValue;
    }
    if (changes && changes.searchEngine) {
      this.isDisabledSenderBtn =
        this.searchEngine &&
        this.searchEngine.length <= 0 &&
        this.agentInfo &&
        this.agentInfo.agentSubType === 'deepresearch';
      this.disabledSender.emit(this.isDisabledSenderBtn);
    }
    if (changes && changes.agentType) {
      this.isDisabledSenderBtn =
        this.searchEngine &&
        this.searchEngine.length <= 0 &&
        this.agentInfo &&
        this.agentInfo.agentSubType === 'deepresearch';
      this.disabledSender.emit(this.isDisabledSenderBtn);
    }
    this.senderTip = this.getSenderTip();
  }

  ngOnDestroy(): void {
    // 释放未发送附件的本地预览 blob URL；已发送消息的 blob 归聊天历史（dialogHistory）所有，
    // 由 preview-debug 在清空对话（clearChat）/面板销毁（ngOnDestroy）时统一释放
    this.uploadData.forEach((item) => this.revokeImg(item));
    this.destroy$.next();
    this.destroy$.complete();
  }

  /** 释放附件的本地预览 blob URL，防止长会话内存泄漏 */
  private revokeImg(item?: FileItem): void {
    if (item?.img) {
      URL.revokeObjectURL(item.img);
      item.img = undefined;
    }
  }

  private getSenderTip() {
    let tip = '';
    if (this.isDisableSender) {
      tip = this.senderDiabledTip;
    }
    return !tip && this.isDisabledSenderBtn ? this.i18n.transform('deepresearch-no-search') : tip;
  }

  public setContent(content: string) {
    this.content = content;
    this.onInput();
  }

  public onFocus() {
    this.isInput = true;
  }

  public onBlur() {
    // 延时处理blur，防止点击功能图标时会先触发blur，然后才触发图标点击事件
    const timer = setTimeout(() => {
      if (this.recording) {
        return;
      }
      this.isInput = false;
      clearTimeout(timer);
    }, 100);
  }

  public onSend() {
    if( this.isDisableSender){
      return;
    }
    if (this.isDisabledSenderBtn || this.showConvertAudio) {
      this.disabledSender.emit(true);
      return;
    }
    if (
      this.sending || // 正在发送
      this.recording || // 正在录音
      this.uploading || // 正在上传文件
      !this.showSend // 用户query内容为空
    ) {
      return;
    }
    this.send.emit({
      role: 'user',
      content: this.content.trim(),
      uploadData: this.uploadData,
    });
    this.textarea?.nativeElement.blur();
    this.showSend = false;
    this.content = '';
    this.uploadData = [];
    setTimeout(()=> {
      this.checkContentWidth();
    });
  }

  public onStop() {
    this.stop.emit();
  }

  public onInput() {
    this.showSend = this.content.trim().length !== 0;
  }

  public onClear() {
    this.aiAnswerListService.aiAnswerList = [];
    this.clear.emit();
  }

  public uploadFile() {
    if (this.uploadData.length >= 20) {
      return;
    }
    this.fileInput.nativeElement.click();
  }

  public onUploadFile(e: Event) {
    const input = e.target as HTMLInputElement;
    const files = Array.from(input.files ?? []);
    input.value = '';
    this.handleFiles(files);
  }

  /** Ctrl+V 粘贴剪贴板中的图片，复用附件上传流程 */
  public onPaste(event: ClipboardEvent): void {
    if (!this.canUploadFile()) {
      return;
    }
    const files = this.extractClipboardImages(event);
    if (!files.length) {
      return;
    }
    event.preventDefault();
    this.handleFiles(files);
  }

  public onDragOver(event: DragEvent): void {
    if (!this.canUploadFile() || !event.dataTransfer?.types?.includes('Files')) {
      return;
    }
    event.preventDefault();
    event.dataTransfer.dropEffect = 'copy';
  }

  public onDrop(event: DragEvent): void {
    if (!this.canUploadFile()) {
      return;
    }
    const files = Array.from(event.dataTransfer?.files ?? []);
    if (!files.length) {
      return;
    }
    event.preventDefault();
    this.handleFiles(files);
  }

  /** 校验并上传一批文件：文件选择、粘贴、拖拽共用 */
  private handleFiles(files: File[]) {
    // 上一批未传完时不再开新批次：多批次并行会提前把 uploading 置回 false，
    // 导致 onSend 在附件 URL 尚未就绪时放行发送。
    if (this.uploading) {
      return;
    }
    const acceptedFiles = (files || []).filter((file) => this.isAcceptedFile(file));
    if (acceptedFiles.length !== (files || []).length) {
      MessageComponent.showWarn(this.i18n.transform('file_type_error'));
    }
    const len = acceptedFiles.length;
    if (len <= 0) {
      return;
    }
    if (len + this.uploadData.length > 20) {
      MessageComponent.showWarn(
        this.i18n.transform('upload_max_files_tip'),
      );
      return;
    }
    // 同名文件整批拒绝（完整文件名含后缀，忽略大小写）
    if (
      acceptedFiles.some((f) =>
        this.uploadData.some(
          (u) => u.name.toLowerCase() === f.name.toLowerCase(),
        ),
      )
    ) {
      MessageComponent.showWarn(
        this.i18n.transform('duplicate_files_rejected_tip'),
      );
      return;
    }
    this.uploading = true;
    const validFiles: FileItem[] = acceptedFiles.flatMap((file) => {
      const ext = file.name.split('.').pop()?.toLowerCase() || '';
      const isImage = ['png', 'jpeg', 'gif', 'webp', 'jpg'].includes(ext);
      const limit = isImage ? 5 * 1024 * 1024 : this.configServ.getFileMaxSizeKb() * 1024;

      if (file.size > limit) {
        MessageComponent.showWarn(
          this.i18n.transform(
            isImage
              ? 'image_size_cannot_exceed_5mb'
              : 'file_size_cannot_exceed',
            isImage ? undefined : { size: formatUploadSizeMb(this.configServ.getFileMaxSizeKb()) },
          ),
        );
        return [];
      }

      return [
        {
          progress: 'loading',
          type: isImage ? 'image' : 'file',
          name: file.name,
          url: '',
          img: isImage && this.enableImageLocalPreview ? URL.createObjectURL(file) : undefined,
          file,
          isImage,
          fileId: uuidV4(),
          controller: new AbortController(),
        },
      ];
    });
    validFiles.forEach((item) => this.uploadData.push(item));
    this.checkContentWidth();
    setTimeout(() => {
      from(validFiles)
        .pipe(
          takeUntil(this.destroy$),
          concatMap((item) => {
            const { file, isImage, controller } = item;
            const formData = new FormData();
            formData.append('file', file);
            formData.append('is_image', JSON.stringify(isImage));
            return from(
              this.appAgentServe.uploadFile(formData, controller.signal),
            ).pipe(
              tap((res) => {
                item.progress = 'succeeded';
                item.url = res.url;
              }),
              catchError(() => {
                this.revokeImg(item);
                this.uploadData = this.uploadData.filter((f) => f.fileId !== item.fileId);
                this.checkContentWidth();
                return of(null);
              }),
            );
          }),
          finalize(() => {
            this.uploading = false;
            this.checkContentWidth();
          }),
        )
        .subscribe();
    });
  }

  /** 是否允许通过粘贴/拖拽添加附件 */
  private canUploadFile(): boolean {
    return (
      this.isShowFileUpload &&
      !this.disabled &&
      !this.isDisableSender &&
      !this.recording &&
      !this.uploading
    );
  }

  private isAcceptedFile(file: File): boolean {
    const ext = `.${file.name.split('.').pop()?.toLowerCase() || ''}`;
    return this.fileAccept
      .split(',')
      .map((item) => item.trim().toLowerCase())
      .includes(ext);
  }

  private extractClipboardImages(event: ClipboardEvent): File[] {
    const clipboardData = event.clipboardData;
    if (!clipboardData) {
      return [];
    }
    const files: File[] = [];
    Array.from(clipboardData.items ?? []).forEach((item, index) => {
      if (item.kind !== 'file' || !item.type.startsWith('image/')) {
        return;
      }
      const file = item.getAsFile();
      if (file) {
        files.push(this.renamePastedImage(file, index));
      }
    });
    if (!files.length && clipboardData.files?.length) {
      Array.from(clipboardData.files).forEach((file, index) => {
        if (file.type.startsWith('image/')) {
          files.push(this.renamePastedImage(file, index));
        }
      });
    }
    return files;
  }

  /** 剪贴板图片常名为 image.png/空，重命名避免同名去重误拦截 */
  private renamePastedImage(file: File, index: number): File {
    const extMap: Record<string, string> = {
      'image/png': 'png',
      'image/jpeg': 'jpg',
      'image/gif': 'gif',
      'image/webp': 'webp',
    };
    const nameExt = file.name.split('.').pop()?.toLowerCase() || '';
    const ext = extMap[file.type] || nameExt || 'png';
    return new File([file], `pasted-image-${Date.now()}-${index}.${ext}`, {
      type: file.type,
    });
  }

  public removeFile(i: number) {
    this.revokeImg(this.uploadData[i]);
    this.uploadData.splice(i, 1);
    if (!this.uploadData.length) {
      this.checkContentWidth();
    }
  }

  /** 清空全部已上传附件 */
  public clearAllUploadData(): void {
    if (this.uploading) {
      return;
    }
    this.uploadData.forEach((item) => this.revokeImg(item));
    this.uploadData = [];
    this.checkContentWidth();
  }

  public startRecording() {
    this.recording = true;
    this.timerFn();
    this.isInput = true;
    this.voiceService.startRecording();
    this.checkContentWidth();
  }

  public timerFn() {
    this.remainingTime = 0;
    this.timerId = setInterval(() => {
      this.remainingTime++;

      // 当时间到0时，清除计时器并提示
      if (this.remainingTime === 60) {
        clearInterval(this.timerId);
        this.stopRecording(true);
      }
    }, 1000);
  }

  public stopRecording(hasPermission: boolean) {
    this.recording = false;
    clearInterval(this.timerId);
    this.voiceService.stop();
    if (hasPermission) {
      this.showConvertAudio = true;
    }
  }

  public addFileTemplate() {
    if (this.disabled || this.fileInfo.disabled) {
      return;
    }
    this.fileTemplate.emit('change');
  }

  @HostListener('keydown', ['$event'])
  onKeydown(event: KeyboardEvent) {

    if (event.key === 'Enter') {
      if (event.ctrlKey || event.altKey) {
        // ctrl+enter
        this.content += '\n';
        this.checkContentWidth();
      } else {
        this.onSend();
      }
      event.preventDefault();
    }
  }


  onClick(e) {
    e.stopPropagation();
  }

  deleteTemplate() {
    if (this.disabled || this.fileInfo.disabled) {
      return;
    }
    this.fileTemplate.emit('delete');
  }

  handelTask(type, item, indexObj) {
    switch (type) {
      case 'change':
        this.addFileTemplate();
        return;
      case 'delete':
        this.deleteTemplate();
        return;

      default:
        return;
    }
  }


  // 检查内容宽度是否小于 input 容器宽度
  checkContentWidth() {
    this.onInput();
    let inputWidth;
    let contentWidth;
    let inputEl;
    if(!this.singleInput && !this.textarea) {
      return;
    }

    if (/\n|\r\n/.test(this.content)) {
      this.isSingleRow = false;
      setTimeout(() => {
        this.textarea.nativeElement.focus();
      }, 0);
      return;
    }
    if (this.isSingleRow) {
      inputEl = this.singleInput.nativeElement;
      inputWidth = inputEl.offsetWidth;
      contentWidth = this.measureTextWidth(inputEl.value, inputEl);

    } else {
      inputEl = this.textarea.nativeElement;
      inputWidth = inputEl.offsetWidth;
      contentWidth = this.measureTextWidth(inputEl.value, inputEl) + 95;
    }

    let singleWidth = contentWidth <= inputWidth;


    this.isSingleRow = !this.showConvertAudio &&
      singleWidth &&
      !this.recording &&
      this.uploadData.length === 0 &&
      !this.isRuntime;

    if (!this.isSingleRow) {
      setTimeout(() => {
        this.textarea.nativeElement.focus();
      }, 0);
    } else {
      setTimeout(() => {
        this.singleInput.nativeElement.focus();
      }, 0);
    }
  }

  // 测量文本宽度
  measureTextWidth(text: string, inputEl: HTMLInputElement): number {
    const canvas = document.createElement('canvas');
    const context = canvas.getContext('2d');
    if (!context) return 0;

    // 设置与 input 相同的字体样式
    const font = window.getComputedStyle(inputEl).font;
    context.font = font;

    return context.measureText(text).width;
  }



}
