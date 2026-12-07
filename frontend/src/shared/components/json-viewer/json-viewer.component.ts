import { Component, Input, SimpleChanges } from '@angular/core';
import { MODULES } from '@shared/modules';
import { I18NEXT_NAMESPACE } from 'angular-i18next';
import { I18nNamespace } from '@i18n';

@Component({
  selector: 'json-viewer',
  templateUrl: './json-viewer.component.html',
  styleUrls: ['./json-viewer.component.less'],
  standalone: true,
  imports: [MODULES],
  providers: [
    {
      provide: I18NEXT_NAMESPACE,
      useValue: [I18nNamespace.AGENT_CENTER],
    },
  ],
})
export class JsonViewerComponent {
  @Input() jsonData: { [key: string]: any } | Array<any> | string;

  @Input() keyIndex?: number | string;

  @Input() preOpen?: boolean = true;

  // 是否去掉键名与字符串值的外层引号：默认保留（与既有各调用方显示一致），
  // 仅调试详情等需要还原旧版回显形态的场景按需开启；开启后嵌套层级同样生效
  @Input() hideQuotes?: boolean = false;

  public dataType: string;

  public showData: { [key: string]: any } | Array<any> | string;

  public localOpen: boolean;

  public keyIndexType: string | number | undefined;

  constructor() {
    this.localOpen = this.preOpen;
  }

  isObjectItem(
    item: { [key: string]: any } | Array<any> | string
  ): item is { [key: string]: any } {
    return typeof item === 'object' && item !== null;
  }

  isArrayItem(
    item: { [key: string]: any } | Array<any> | string
  ): item is Array<any> {
    return typeof item === 'object' && item !== null;
  }

  ngOnChanges(changes: SimpleChanges): void {
    // 任一入参变化都重算展示形态（hideQuotes 单独变化时也需刷新）
    const data = this.jsonData;
    const preOpen = changes.preOpen?.currentValue;
    const keyIndex = changes.keyIndex !== undefined ? changes.keyIndex.currentValue : this.keyIndex;

    if (data && typeof data === 'object' && !Array.isArray(data)) {
      this.dataType = 'object';
      this.showData = data;
    } else if (Array.isArray(data)) {
      this.dataType = 'array';
      this.showData = data;
    } else if (data === null) {
      this.dataType = 'null';
      this.showData = String(data);
    } else if (typeof data === 'string') {
      this.dataType = 'string';
      // hideQuotes 开启时字符串按原文回显（"0.0" 显示为 0.0），
      // 与调试详情里数值/布尔的回显形态统一；空字符串保留 "" 以便与"无值"区分
      if (this.hideQuotes) {
        this.showData = data === '' ? '""' : data;
      } else {
        this.showData = keyIndex === undefined ? data : `"${data}"`;
      }
    } else {
      this.dataType = typeof data;
      this.showData = String(data);
    }

    if (preOpen !== undefined) {
      this.localOpen = preOpen;
    }

    if (keyIndex !== undefined) {
      this.keyIndexType = typeof keyIndex;
    }
  }

  public getObjectLength(data: { [key: string]: any }) {
    return Object.entries(data).length;
  }
}
