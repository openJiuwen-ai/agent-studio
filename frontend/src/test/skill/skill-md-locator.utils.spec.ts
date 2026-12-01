import {
  SKILL_MD_FILE_NAME,
  SkillTreeNodeLike,
  findSkillMdNode,
  isMacOsMetadata,
  isSkillMdPath,
  locateSkillMdEntry,
} from '../../agentcore/library/skill/utils/skill-md-locator.utils';

// issue 1489：Skill 导入格式限制放宽后，前端两处 SKILL.md 定位逻辑的纯函数测试：
// 1. locateSkillMdEntry —— 导入弹窗预校验，在 zip 条目路径中定位 SKILL.md；
// 2. findSkillMdNode —— 详情页文件树递归查找 SKILL.md。
// 两者均与后端 ZipValidationUtils.validateDirectoryStructure 的递归定位规则一致：
// 根级优先，否则取带 frontmatter 的、路径最浅的唯一一份；不再限制目录层级 / 根级额外目录 / 目录名与 name 一致。

/** 构造文件树节点：有 children 即视为目录 */
function dir(label: string, children: SkillTreeNodeLike[]): SkillTreeNodeLike {
  return { label, isDir: true, children };
}

function file(label: string): SkillTreeNodeLike {
  return { label, isDir: false };
}

/** 以 Set 模拟"带有效 frontmatter（name/description 非空）"的 SKILL.md 集合 */
function hasFrontmatterOf(paths: string[]): (path: string) => boolean {
  const set = new Set(paths);
  return path => set.has(path);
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
  it('空树 → undefined', () => {
    expect(findSkillMdNode([])).toBeUndefined();
  });

  it('树根下的 SKILL.md 优先（平铺结构）', () => {
    const skillMd = file(SKILL_MD_FILE_NAME);
    const located = findSkillMdNode([dir('scripts', [file('run.py')]), skillMd]);
    expect(located?.node).toBe(skillMd);
    expect(located?.ancestors).toEqual([]);
  });

  it('当前包根下的 SKILL.md（单文件夹结构）→ 祖先为该目录', () => {
    const skillMd = file('SKILL.md');
    const mySkill = dir('my-skill', [dir('references', [file('guide.md')]), skillMd]);
    const located = findSkillMdNode([mySkill]);
    expect(located?.node).toBe(skillMd);
    expect(located?.ancestors).toEqual([mySkill]);
  });

  it('根级含额外目录（sortTree 后 assets/ 排在 my-skill/ 之前）→ 仍能找到 my-skill/SKILL.md', () => {
    const skillMd = file('SKILL.md');
    const assets = dir('assets', [file('style.css')]);
    const mySkill = dir('my-skill', [skillMd]);
    const located = findSkillMdNode([assets, mySkill]);
    expect(located?.node).toBe(skillMd);
    expect(located?.ancestors).toEqual([mySkill]);
  });

  it('更深层级 a/b/SKILL.md → 祖先为 [a, b]', () => {
    const skillMd = file('SKILL.md');
    const b = dir('b', [skillMd, file('run.py')]);
    const a = dir('a', [b]);
    const located = findSkillMdNode([a]);
    expect(located?.node).toBe(skillMd);
    expect(located?.ancestors).toEqual([a, b]);
  });

  it('同深度多份时取树中顺序靠前的一份（sortTree 字母序，结果确定）', () => {
    const aSkillMd = file('SKILL.md');
    const bSkillMd = file('SKILL.md');
    expect(findSkillMdNode([dir('a', [aSkillMd]), dir('b', [bSkillMd])])?.node).toBe(aSkillMd);
  });

  it('文件名大小写不敏感，且目录名为 SKILL.md 时不算文件', () => {
    const skillMd = file('skill.md');
    const tree = [dir('SKILL.md', [skillMd])];
    expect(findSkillMdNode(tree)?.node).toBe(skillMd);
    expect(findSkillMdNode(tree)?.ancestors.length).toBe(1);
  });

  it('树中不存在 SKILL.md → undefined', () => {
    expect(findSkillMdNode([dir('my-skill', [file('README.md'), file('myskill.md')])])).toBeUndefined();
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
});
