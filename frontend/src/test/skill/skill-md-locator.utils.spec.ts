import {
  SKILL_MD_FILE_NAME,
  SkillMdLocation,
  SkillTreeNodeLike,
  findSkillMdNode,
  hasValidSkillMdFrontmatter,
  isMacOsMetadata,
  isSkillMdPath,
  locateSkillMdEntry,
  parseSkillMdFrontmatter,
} from '../../agentcore/library/skill/utils/skill-md-locator.utils';

// issue 1489：Skill 导入格式限制放宽后，前端两处 SKILL.md 定位逻辑的纯函数测试：
// 1. locateSkillMdEntry —— 导入弹窗预校验，在 zip 条目路径中定位 SKILL.md；
// 2. findSkillMdNode —— 详情页文件树中定位自动打开的 SKILL.md。
// 两者共用同一套消歧规则（selectSkillMdCandidate），并与后端 ZipValidationUtils.validateDirectoryStructure 一致：
// 根级优先，否则取带 frontmatter 的、路径最浅的唯一一份；macOS 打包元数据（任意路径段）不参与；
// 不再限制目录层级 / 根级额外目录 / 目录名与 name 一致。

/** 测试用文件树节点：content 模拟详情页下载解压后 fflate 产出的 Uint8Array */
type TestNode = SkillTreeNodeLike & { content?: Uint8Array };

/** 构造文件树节点：有 children 即视为目录 */
function dir(label: string, children: TestNode[]): TestNode {
  return { label, isDir: true, children };
}

function file(label: string, content = ''): TestNode {
  return { label, isDir: false, content: new TextEncoder().encode(content) };
}

/** 带有效 frontmatter（name/description 非空）的 SKILL.md 内容 */
const SKILL_MD_WITH_FRONTMATTER = ['---', 'name: my-skill', 'description: does something useful', '---', '', '# my-skill'].join('\n');

/** 不带 frontmatter 的 SKILL.md：碰巧同名的普通文档 */
const SKILL_MD_WITHOUT_FRONTMATTER = '# just a plain document named SKILL.md\n';

function skillMd(content = SKILL_MD_WITH_FRONTMATTER): TestNode {
  return file(SKILL_MD_FILE_NAME, content);
}

/** 以 Set 模拟"带有效 frontmatter（name/description 非空）"的 SKILL.md 集合 */
function hasFrontmatterOf(paths: string[]): (path: string) => boolean {
  const set = new Set(paths);
  return path => set.has(path);
}

/** 与详情页 openSkillMd() 相同的接线：解码节点 content 后按"name/description 非空"判定 frontmatter */
function hasFrontmatterInTree(loc: SkillMdLocation<TestNode>): boolean {
  return hasValidSkillMdFrontmatter(new TextDecoder().decode(loc.node.content));
}

/** 定位结果的可读路径（祖先目录 + 文件名），便于断言；未定位到时为 undefined */
function pathOf(loc: SkillMdLocation<TestNode> | undefined): string | undefined {
  return loc ? [...loc.ancestors.map(node => node.label), loc.node.label].join('/') : undefined;
}

describe('skill-md-locator.utils — locateSkillMdEntry（导入弹窗预校验）', () => {
  describe('放宽项：以下结构均可导入', () => {
    it('平铺根级 SKILL.md（含任意附属文件/目录）', () => {
      const paths = ['SKILL.md', '_meta.json', 'scripts/run.py', 'tests/test.py'];
      expect(locateSkillMdEntry(paths, hasFrontmatterOf(['SKILL.md']))).toBe('SKILL.md');
    });

    it('单文件夹 {name}/SKILL.md（向后兼容）', () => {
      expect(locateSkillMdEntry(['my-skill/SKILL.md', 'README.md'], hasFrontmatterOf(['my-skill/SKILL.md']))).toBe('my-skill/SKILL.md');
    });

    it('目录名与 name 不一致不再影响定位（定位只看路径，不比对 name）', () => {
      expect(locateSkillMdEntry(['my-skill/SKILL.md'], hasFrontmatterOf(['my-skill/SKILL.md']))).toBe('my-skill/SKILL.md');
    });

    it('根级额外文件/目录：assets/style.css + my-skill/SKILL.md（assets 字母序在前）', () => {
      const paths = ['assets/style.css', 'README.md', 'my-skill/SKILL.md'];
      expect(locateSkillMdEntry(paths, hasFrontmatterOf(['my-skill/SKILL.md']))).toBe('my-skill/SKILL.md');
    });

    it('更深层级 a/b/SKILL.md', () => {
      const paths = ['a/b/scripts/run.py', 'a/b/SKILL.md'];
      expect(locateSkillMdEntry(paths, hasFrontmatterOf(['a/b/SKILL.md']))).toBe('a/b/SKILL.md');
    });

    it('多份带 frontmatter 的 SKILL.md 分布在不同深度 → 取最浅的一份', () => {
      const paths = ['a/SKILL.md', 'a/b/SKILL.md'];
      expect(locateSkillMdEntry(paths, hasFrontmatterOf(['a/SKILL.md', 'a/b/SKILL.md']))).toBe('a/SKILL.md');
    });

    it('全部不带 frontmatter 时仍定位到最浅的一份，便于提示"name/description 为空"', () => {
      const paths = ['my-skill/SKILL.md', 'my-skill/docs/guide.md'];
      expect(locateSkillMdEntry(paths, hasFrontmatterOf([]))).toBe('my-skill/SKILL.md');
    });

    it('根级 SKILL.md 不带 frontmatter、子目录带 → 回落选用子目录那份', () => {
      const paths = ['SKILL.md', 'sub/SKILL.md'];
      expect(locateSkillMdEntry(paths, hasFrontmatterOf(['sub/SKILL.md']))).toBe('sub/SKILL.md');
    });

    it('macOS 打包元数据不参与定位（__MACOSX/、.DS_Store、._*）', () => {
      const paths = ['__MACOSX', '__MACOSX/._my-skill', '__MACOSX/my-skill/._SKILL.md', '.DS_Store', 'my-skill/.DS_Store', 'my-skill/._SKILL.md', 'my-skill/SKILL.md'];
      expect(locateSkillMdEntry(paths, hasFrontmatterOf(['my-skill/SKILL.md']))).toBe('my-skill/SKILL.md');
    });

    it('__MACOSX/ 下即使有带 frontmatter 的 SKILL.md 也不参与歧义判定', () => {
      const paths = ['__MACOSX/SKILL.md', 'my-skill/SKILL.md'];
      expect(locateSkillMdEntry(paths, hasFrontmatterOf(['__MACOSX/SKILL.md', 'my-skill/SKILL.md']))).toBe('my-skill/SKILL.md');
    });

    it('嵌套的 my-skill/__MACOSX/SKILL.md 同样是元数据：只剩它时视为没有 SKILL.md，也不构成根级歧义', () => {
      // 与后端 isMacOsMetadata 一致：__MACOSX 出现在任意路径段都跳过。
      // 修正前前端只看首段，会把它当成合法候选，导入前预校验与后端得出相反结论
      expect(locateSkillMdEntry(['my-skill/__MACOSX/SKILL.md'], hasFrontmatterOf(['my-skill/__MACOSX/SKILL.md']))).toBeNull();
      expect(locateSkillMdEntry(['my-skill/__MACOSX/SKILL.md', 'my-skill/SKILL.md'], hasFrontmatterOf(['my-skill/__MACOSX/SKILL.md', 'my-skill/SKILL.md']))).toBe('my-skill/SKILL.md');
    });

    it('文件名大小写不敏感（skill.md）', () => {
      expect(locateSkillMdEntry(['my-skill/skill.md'], hasFrontmatterOf(['my-skill/skill.md']))).toBe('my-skill/skill.md');
    });
  });

  describe('仍应拒绝（歧义 / 缺失）', () => {
    it('没有任何 SKILL.md', () => {
      expect(locateSkillMdEntry(['my-skill/README.md', 'docs/file1.txt'], hasFrontmatterOf([]))).toBeNull();
    });

    it('根级与子目录同时存在带 frontmatter 的 SKILL.md', () => {
      const paths = ['SKILL.md', 'subdir/SKILL.md'];
      expect(locateSkillMdEntry(paths, hasFrontmatterOf(['SKILL.md', 'subdir/SKILL.md']))).toBeNull();
    });

    it('dir1/SKILL.md 与 dir2/SKILL.md 同层且都带 frontmatter', () => {
      const paths = ['dir1/SKILL.md', 'dir2/SKILL.md'];
      expect(locateSkillMdEntry(paths, hasFrontmatterOf(['dir1/SKILL.md', 'dir2/SKILL.md']))).toBeNull();
    });

    it('深层同层多份带 frontmatter（x/a/SKILL.md 与 x/b/SKILL.md）', () => {
      const paths = ['x/a/SKILL.md', 'x/b/SKILL.md'];
      expect(locateSkillMdEntry(paths, hasFrontmatterOf(['x/a/SKILL.md', 'x/b/SKILL.md']))).toBeNull();
    });

    it('根级带 frontmatter 时，仅排除 macOS 元数据后的子目录 SKILL.md 才算歧义', () => {
      const paths = ['SKILL.md', 'notes/SKILL.md'];
      // 子目录 SKILL.md 不带 frontmatter（普通文档）→ 不歧义，选根级
      expect(locateSkillMdEntry(paths, hasFrontmatterOf(['SKILL.md']))).toBe('SKILL.md');
    });
  });
});

describe('skill-md-locator.utils — findSkillMdNode（详情页文件树）', () => {
  describe('原有行为保留', () => {
    it('空树 → undefined', () => {
      expect(findSkillMdNode([])).toBeUndefined();
    });

    it('树根下的 SKILL.md 优先（平铺结构）', () => {
      const skillMdNode = skillMd();
      const located = findSkillMdNode([dir('scripts', [file('run.py')]), skillMdNode]);
      expect(located?.node).toBe(skillMdNode);
      expect(located?.ancestors).toEqual([]);
    });

    it('当前包根下的 SKILL.md（单文件夹结构）→ 祖先为该目录', () => {
      const skillMdNode = skillMd();
      const mySkill = dir('my-skill', [dir('references', [file('guide.md')]), skillMdNode]);
      const located = findSkillMdNode([mySkill]);
      expect(located?.node).toBe(skillMdNode);
      expect(located?.ancestors).toEqual([mySkill]);
    });

    it('根级含额外目录（sortTree 后 assets/ 排在 my-skill/ 之前）→ 仍能找到 my-skill/SKILL.md', () => {
      const skillMdNode = skillMd();
      const assets = dir('assets', [file('style.css')]);
      const mySkill = dir('my-skill', [skillMdNode]);
      const located = findSkillMdNode([assets, mySkill]);
      expect(located?.node).toBe(skillMdNode);
      expect(located?.ancestors).toEqual([mySkill]);
    });

    it('更深层级 a/b/SKILL.md → 祖先为 [a, b]', () => {
      const skillMdNode = skillMd();
      const b = dir('b', [skillMdNode, file('run.py')]);
      const a = dir('a', [b]);
      const located = findSkillMdNode([a]);
      expect(located?.node).toBe(skillMdNode);
      expect(located?.ancestors).toEqual([a, b]);
    });

    it('文件名大小写不敏感，且目录名为 SKILL.md 时不算文件', () => {
      const skillMdNode = file('skill.md', SKILL_MD_WITH_FRONTMATTER);
      const tree = [dir('SKILL.md', [skillMdNode])];
      expect(findSkillMdNode(tree)?.node).toBe(skillMdNode);
      expect(findSkillMdNode(tree)?.ancestors.length).toBe(1);
    });

    it('树中不存在 SKILL.md → undefined', () => {
      expect(findSkillMdNode([dir('my-skill', [file('README.md'), file('myskill.md')])])).toBeUndefined();
    });
  });

  describe('歧义规则与 locateSkillMdEntry 保持一致', () => {
    it('同深度多份（a/SKILL.md 与 b/SKILL.md）→ 歧义返回 undefined，不再取树中顺序靠前的一份', () => {
      // 原用例断言"同深度多份取树中顺序靠前的一份"，与 locateSkillMdEntry / 后端 validateDirectoryStructure 冲突：
      // 最浅层出现多份候选即歧义（后端直接拒绝导入）。详情页若仍按 sortTree 字母序取靠前的一份，
      // 就会自动打开一个后端并未选中的文件，因此改为与 locateSkillMdEntry 一致：歧义时不自动打开任何文件。
      const tree = [dir('a', [skillMd(SKILL_MD_WITHOUT_FRONTMATTER)]), dir('b', [skillMd(SKILL_MD_WITHOUT_FRONTMATTER)])];
      // 全部不带 frontmatter：按全部候选消歧 → 同层两份 → 歧义
      expect(findSkillMdNode(tree)).toBeUndefined();
      expect(findSkillMdNode(tree, hasFrontmatterInTree)).toBeUndefined();
      // 都带 frontmatter 同样歧义（与 locateSkillMdEntry(['dir1/SKILL.md','dir2/SKILL.md']) 为 null 一致）
      expect(findSkillMdNode([dir('a', [skillMd()]), dir('b', [skillMd()])], hasFrontmatterInTree)).toBeUndefined();
    });

    it('同深度多份但仅一份带 frontmatter → 选带 frontmatter 的那份', () => {
      const real = skillMd();
      const b = dir('b', [real]);
      const located = findSkillMdNode([dir('a', [skillMd(SKILL_MD_WITHOUT_FRONTMATTER)]), b], hasFrontmatterInTree);
      expect(located?.node).toBe(real);
      expect(located?.ancestors).toEqual([b]);
    });

    it('多份带 frontmatter 分布在不同深度 → 取最浅的一份', () => {
      const shallow = skillMd();
      const a = dir('a', [shallow, dir('b', [skillMd()])]);
      expect(pathOf(findSkillMdNode([a], hasFrontmatterInTree))).toBe('a/SKILL.md');
    });

    it('深层带 frontmatter 的入口优先于更浅的普通文档：a/SKILL.md（无）+ a/b/SKILL.md（有）→ a/b/SKILL.md', () => {
      const real = skillMd();
      const b = dir('b', [real]);
      const a = dir('a', [skillMd(SKILL_MD_WITHOUT_FRONTMATTER), b]);
      const located = findSkillMdNode([a], hasFrontmatterInTree);
      expect(located?.node).toBe(real);
      expect(located?.ancestors).toEqual([a, b]);
    });
  });

  describe('检视意见①：按 frontmatter 消歧，而不是见到第一个 SKILL.md 就返回', () => {
    it('根级无 frontmatter 的普通 SKILL.md + sub/SKILL.md 带 frontmatter → 打开子目录那份，祖先为 [sub]', () => {
      const rootDoc = skillMd(SKILL_MD_WITHOUT_FRONTMATTER);
      const real = skillMd();
      const sub = dir('sub', [real]);
      // sortTree 后目录在前、文件在后；两种顺序结果一致，根级普通文档不再被选中
      const located = findSkillMdNode([sub, rootDoc], hasFrontmatterInTree);
      expect(located?.node).toBe(real);
      expect(located?.ancestors).toEqual([sub]);
      expect(pathOf(located)).toBe('sub/SKILL.md');
      expect(pathOf(findSkillMdNode([rootDoc, sub], hasFrontmatterInTree))).toBe('sub/SKILL.md');
    });

    it('根级带 frontmatter 且子目录也带 frontmatter → 歧义，不随便打开错误文件（undefined）', () => {
      const tree = [skillMd(), dir('sub', [skillMd()])];
      expect(findSkillMdNode(tree, hasFrontmatterInTree)).toBeUndefined();
    });

    it('根级带 frontmatter、子目录 SKILL.md 只是普通文档 → 选根级', () => {
      const root = skillMd();
      const tree = [root, dir('notes', [skillMd(SKILL_MD_WITHOUT_FRONTMATTER)])];
      expect(findSkillMdNode(tree, hasFrontmatterInTree)?.node).toBe(root);
    });

    it('根级与子目录都不带 frontmatter → 仍选根级（与 locateSkillMdEntry 一致，便于提示 name/description 为空）', () => {
      const root = skillMd(SKILL_MD_WITHOUT_FRONTMATTER);
      const tree = [root, dir('notes', [skillMd(SKILL_MD_WITHOUT_FRONTMATTER)])];
      expect(findSkillMdNode(tree, hasFrontmatterInTree)?.node).toBe(root);
    });

    it('hasFrontmatter 回调收到候选的定位结果（node + ancestors），调用方可据此读取 content', () => {
      const seen: string[] = [];
      const real = skillMd();
      const sub = dir('sub', [real]);
      findSkillMdNode([skillMd(SKILL_MD_WITHOUT_FRONTMATTER), sub], loc => {
        seen.push(`${pathOf(loc)}:${loc.ancestors.length}`);
        return hasFrontmatterInTree(loc);
      });
      expect(seen).toEqual(jasmine.arrayContaining(['SKILL.md:0', 'sub/SKILL.md:1']));
    });
  });

  describe('检视意见②：跳过 macOS 打包元数据（与 isMacOsMetadata / locateSkillMdEntry 一致）', () => {
    it('__MACOSX/SKILL.md 诱饵排在 my-skill/SKILL.md 之前（sortTree 字母序）→ 打开 my-skill 那份，不打开诱饵', () => {
      const decoy = skillMd();
      const real = skillMd();
      const mySkill = dir('my-skill', [real]);
      const located = findSkillMdNode([dir('__MACOSX', [decoy]), mySkill], hasFrontmatterInTree);
      expect(located?.node).toBe(real);
      expect(located?.ancestors).toEqual([mySkill]);
      expect(located?.node).not.toBe(decoy);
      expect(pathOf(located)).toBe('my-skill/SKILL.md');
    });

    it('不传 hasFrontmatter 时同样跳过 __MACOSX 诱饵', () => {
      const real = skillMd(SKILL_MD_WITHOUT_FRONTMATTER);
      expect(findSkillMdNode([dir('__MACOSX', [skillMd()]), dir('my-skill', [real])])?.node).toBe(real);
    });

    it('诱饵带 frontmatter 而真实入口不带时，也只认非元数据候选 → my-skill/SKILL.md', () => {
      const real = skillMd(SKILL_MD_WITHOUT_FRONTMATTER);
      const located = findSkillMdNode([dir('__MACOSX', [skillMd()]), dir('my-skill', [real])], hasFrontmatterInTree);
      expect(located?.node).toBe(real);
    });

    it('只有 __MACOSX/SKILL.md → undefined', () => {
      expect(findSkillMdNode([dir('__MACOSX', [skillMd()])], hasFrontmatterInTree)).toBeUndefined();
      expect(findSkillMdNode([dir('__MACOSX', [skillMd()])])).toBeUndefined();
    });

    it('嵌套的 my-skill/__MACOSX/SKILL.md 被跳过 → 打开 my-skill/SKILL.md，祖先是 [my-skill] 而非 [my-skill, __MACOSX]', () => {
      const real = skillMd();
      const mySkill = dir('my-skill', [dir('__MACOSX', [skillMd()]), real]);
      const located = findSkillMdNode([mySkill], hasFrontmatterInTree);
      expect(located?.node).toBe(real);
      expect(located?.ancestors).toEqual([mySkill]);
    });

    it('只有嵌套的 my-skill/__MACOSX/SKILL.md → undefined（与 locateSkillMdEntry 为 null 一致）', () => {
      const mySkill = dir('my-skill', [dir('__MACOSX', [skillMd()])]);
      expect(findSkillMdNode([mySkill], hasFrontmatterInTree)).toBeUndefined();
    });

    it('嵌套 __MACOSX 诱饵带 frontmatter、根级 SKILL.md 不带 → 诱饵不参与消歧，仍选根级', () => {
      const root = skillMd(SKILL_MD_WITHOUT_FRONTMATTER);
      const tree = [root, dir('my-skill', [dir('__MACOSX', [skillMd()])])];
      expect(findSkillMdNode(tree, hasFrontmatterInTree)?.node).toBe(root);
    });

    it('._ 前缀目录下的 SKILL.md 与 .DS_Store 不参与', () => {
      const real = skillMd();
      const tree = [dir('._notes', [skillMd()]), dir('my-skill', [file('.DS_Store'), real])];
      const located = findSkillMdNode(tree, hasFrontmatterInTree);
      expect(located?.node).toBe(real);
      expect(pathOf(located)).toBe('my-skill/SKILL.md');
    });
  });
});

describe('skill-md-locator.utils — 路径判定辅助', () => {
  it('isSkillMdPath：仅匹配文件名为 SKILL.md 的条目（大小写不敏感）', () => {
    expect(isSkillMdPath('SKILL.md')).toBeTrue();
    expect(isSkillMdPath('my-skill/SKILL.md')).toBeTrue();
    expect(isSkillMdPath('a\\b\\skill.md')).toBeTrue();
    expect(isSkillMdPath('myskill.md')).toBeFalse();
    expect(isSkillMdPath('SKILL.md.bak')).toBeFalse();
    expect(isSkillMdPath('SKILL.md/README.md')).toBeFalse();
  });

  it('isMacOsMetadata：__MACOSX/、.DS_Store、._*', () => {
    expect(isMacOsMetadata('__MACOSX/._my-skill')).toBeTrue();
    expect(isMacOsMetadata('__macosx/my-skill/._SKILL.md')).toBeTrue();
    expect(isMacOsMetadata('.DS_Store')).toBeTrue();
    expect(isMacOsMetadata('my-skill/.DS_Store')).toBeTrue();
    expect(isMacOsMetadata('my-skill/._SKILL.md')).toBeTrue();
    expect(isMacOsMetadata('my-skill/SKILL.md')).toBeFalse();
    expect(isMacOsMetadata('my-skill/.hidden/skill.md')).toBeFalse();
  });

  it('isMacOsMetadata：__MACOSX 出现在任意路径段均视为元数据（与后端一致，不再只看首段）', () => {
    expect(isMacOsMetadata('__MACOSX/SKILL.md')).toBeTrue();
    expect(isMacOsMetadata('my-skill/__MACOSX/SKILL.md')).toBeTrue();
    expect(isMacOsMetadata('My-Skill/__Macosx/._SKILL.md')).toBeTrue();
    expect(isMacOsMetadata('a/b/__MACOSX/c/SKILL.md')).toBeTrue();
    expect(isMacOsMetadata('a\\b\\__MACOSX\\SKILL.md')).toBeTrue();
    // 需整段精确匹配（大小写不敏感），仅前缀相同不算
    expect(isMacOsMetadata('my-skill/__MACOSX-notes/SKILL.md')).toBeFalse();
    expect(isMacOsMetadata('my-skill/SKILL.md')).toBeFalse();
    expect(isMacOsMetadata('SKILL.md')).toBeFalse();
    expect(isMacOsMetadata('')).toBeFalse();
  });
});

describe('skill-md-locator.utils — frontmatter 判定（导入弹窗与详情页共用）', () => {
  it('无 frontmatter → name/description 为空，判为无效', () => {
    expect(parseSkillMdFrontmatter(SKILL_MD_WITHOUT_FRONTMATTER)).toEqual({ name: '', description: '' });
    expect(hasValidSkillMdFrontmatter(SKILL_MD_WITHOUT_FRONTMATTER)).toBeFalse();
  });

  it('name、description 均非空 → 判为有效', () => {
    expect(parseSkillMdFrontmatter(SKILL_MD_WITH_FRONTMATTER)).toEqual({ name: 'my-skill', description: 'does something useful' });
    expect(hasValidSkillMdFrontmatter(SKILL_MD_WITH_FRONTMATTER)).toBeTrue();
  });

  it('description 使用 | block scalar → 取块内容', () => {
    const content = '---\nname: my-skill\ndescription: |\n  first line\n  second line\n---\n';
    expect(parseSkillMdFrontmatter(content)).toEqual({ name: 'my-skill', description: 'first line\nsecond line' });
    expect(hasValidSkillMdFrontmatter(content)).toBeTrue();
  });

  it('缺字段或字段 trim 后为空 → 判为无效', () => {
    expect(hasValidSkillMdFrontmatter('---\nname: my-skill\n---\n')).toBeFalse();
    expect(hasValidSkillMdFrontmatter('---\ndescription: x\n---\n')).toBeFalse();
    expect(hasValidSkillMdFrontmatter('---\nname:   \ndescription: x\n---\n')).toBeFalse();
    expect(hasValidSkillMdFrontmatter('---\nname: my-skill\ndescription:   \n---\n')).toBeFalse();
  });

  it('只有起始 --- 没有行首结束 --- → 视为无 frontmatter', () => {
    expect(hasValidSkillMdFrontmatter('---\nname: my-skill\ndescription: x\n')).toBeFalse();
  });

  describe('与后端 ZipValidationUtils YAML 解析对齐（检视意见 Medium）', () => {
    it('引号标量去掉引号，不把引号原样展示', () => {
      const content = ['---', 'name: "quoted-skill"', "description: 'Single quoted: description'", '---', '', '# Quoted'].join('\n');
      expect(parseSkillMdFrontmatter(content)).toEqual({ name: 'quoted-skill', description: 'Single quoted: description' });
      expect(hasValidSkillMdFrontmatter(content)).toBeTrue();
    });

    it('description 后跟 block 列表 → 归一成字符串并判有效（后端 String.valueOf(List)）', () => {
      const content = ['---', 'name: list-skill', 'description:', '  - first item', '  - second item', '---', ''].join('\n');
      expect(parseSkillMdFrontmatter(content)).toEqual({ name: 'list-skill', description: '[first item, second item]' });
      expect(hasValidSkillMdFrontmatter(content)).toBeTrue();
    });

    it('description 为 null / ~ / 下一行为 null → 视为缺失，判无效', () => {
      expect(parseSkillMdFrontmatter('---\nname: my-skill\ndescription: null\n---\n')).toEqual({ name: 'my-skill', description: '' });
      expect(hasValidSkillMdFrontmatter('---\nname: my-skill\ndescription: null\n---\n')).toBeFalse();
      expect(hasValidSkillMdFrontmatter('---\nname: my-skill\ndescription: ~\n---\n')).toBeFalse();
      expect(hasValidSkillMdFrontmatter('---\nname: my-skill\ndescription:\n  null\n---\n')).toBeFalse();
    });

    it('description 为 flow 列表 / flow map / 下一行为 map → 归一成字符串并判有效', () => {
      const flowList = '---\nname: flow-skill\ndescription: [alpha, beta]\n---\n';
      expect(parseSkillMdFrontmatter(flowList)).toEqual({ name: 'flow-skill', description: '[alpha, beta]' });
      expect(hasValidSkillMdFrontmatter(flowList)).toBeTrue();

      const flowMap = '---\nname: flow-skill\ndescription: {lang: python, os: linux}\n---\n';
      expect(parseSkillMdFrontmatter(flowMap)).toEqual({ name: 'flow-skill', description: '{lang=python, os=linux}' });
      expect(hasValidSkillMdFrontmatter(flowMap)).toBeTrue();

      const blockMap = '---\nname: flow-skill\ndescription:\n  lang: python\n  os: linux\n---\n';
      expect(parseSkillMdFrontmatter(blockMap)).toEqual({ name: 'flow-skill', description: '{lang=python, os=linux}' });
      expect(hasValidSkillMdFrontmatter(blockMap)).toBeTrue();
    });

    it('空引号标量 trim 后为空 → 判无效（不再把引号当成非空）', () => {
      expect(parseSkillMdFrontmatter('---\nname: ""\ndescription: ""\n---\n')).toEqual({ name: '', description: '' });
      expect(hasValidSkillMdFrontmatter('---\nname: ""\ndescription: ""\n---\n')).toBeFalse();
    });

    it('未加引号的 description 含 ": " 时回退逐行解析，仍能取到字符串', () => {
      const content = '---\nname: lenient-skill\ndescription: Use when: the frontmatter is not strict YAML\nlicense: MIT\n---\n# Lenient';
      expect(parseSkillMdFrontmatter(content)).toEqual({
        name: 'lenient-skill',
        description: 'Use when: the frontmatter is not strict YAML',
      });
      expect(hasValidSkillMdFrontmatter(content)).toBeTrue();
    });

    it('folded block scalar 换行合并为空格', () => {
      const content = '---\nname: folded-skill\ndescription: >\n  Line one.\n  Line two.\n---\n';
      expect(parseSkillMdFrontmatter(content)).toEqual({ name: 'folded-skill', description: 'Line one. Line two.' });
      expect(hasValidSkillMdFrontmatter(content)).toBeTrue();
    });
  });
});
