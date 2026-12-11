import { SkillJumpNodeLike, findSkillFileByJump } from '../../agentcore/library/skill/utils/skill-file-jump.utils';

/** 测试用文件树：path 与 convertToTree 一致，从制品包根累加 */
function dir(label: string, path: string, children: SkillJumpNodeLike[]): SkillJumpNodeLike {
  return { label, path, children };
}

function file(label: string, path: string): SkillJumpNodeLike {
  return { label, path };
}

function pathOf(node: SkillJumpNodeLike | null): string | undefined {
  return node?.path;
}

describe('skill-file-jump.utils — 详情页 markdown 链接跳转', () => {
  const skillMd = file('SKILL.md', 'my-skill/SKILL.md');
  const guide = file('guide.md', 'my-skill/references/guide.md');
  const readme = file('readme.md', 'assets/readme.md');
  const style = file('style.md', 'assets/style.md');
  const nestedNote = file('note.md', 'assets/docs/note.md');
  const tree: SkillJumpNodeLike[] = [
    dir('assets', 'assets', [readme, style, dir('docs', 'assets/docs', [nestedNote])]),
    dir('my-skill', 'my-skill', [skillMd, dir('references', 'my-skill/references', [guide])]),
  ];

  describe('跨根 ../（检视意见 Low）', () => {
    it('从 assets/readme.md 经 ../my-skill/SKILL.md 跳到兄弟根下的文件', () => {
      expect(pathOf(findSkillFileByJump(tree, 'assets/readme.md', '../my-skill/SKILL.md'))).toBe('my-skill/SKILL.md');
    });

    it('从 assets/docs/note.md 经 ../../my-skill/references/guide.md 跨两层到另一根', () => {
      expect(pathOf(findSkillFileByJump(tree, 'assets/docs/note.md', '../../my-skill/references/guide.md'))).toBe(
        'my-skill/references/guide.md'
      );
    });

    it('从 my-skill/references/guide.md 经 ../../assets/style.md 跳到 assets/', () => {
      expect(pathOf(findSkillFileByJump(tree, 'my-skill/references/guide.md', '../../assets/style.md'))).toBe('assets/style.md');
    });
  });

  describe('同根相对跳转保持原行为', () => {
    it('从 my-skill/references/guide.md 经 ../SKILL.md 打开同根 SKILL.md', () => {
      expect(pathOf(findSkillFileByJump(tree, 'my-skill/references/guide.md', '../SKILL.md'))).toBe('my-skill/SKILL.md');
    });

    it('从 my-skill/SKILL.md 经 references/guide.md 进入子目录', () => {
      expect(pathOf(findSkillFileByJump(tree, 'my-skill/SKILL.md', 'references/guide.md'))).toBe('my-skill/references/guide.md');
    });

    it('从 assets/readme.md 经 ./style.md 打开同目录文件', () => {
      expect(pathOf(findSkillFileByJump(tree, 'assets/readme.md', './style.md'))).toBe('assets/style.md');
    });
  });

  describe('绝对路径保持原行为', () => {
    it('单文件夹语义：从 my-skill/references/guide.md 经 /SKILL.md 打开所属根下的 SKILL.md', () => {
      expect(pathOf(findSkillFileByJump(tree, 'my-skill/references/guide.md', '/SKILL.md'))).toBe('my-skill/SKILL.md');
    });

    it('绝对路径按包根能命中时直接打开（/assets/style.md）', () => {
      expect(pathOf(findSkillFileByJump(tree, 'my-skill/SKILL.md', '/assets/style.md'))).toBe('assets/style.md');
    });
  });

  describe('不存在的目标', () => {
    it('相对路径指向不存在的文件 → null', () => {
      expect(findSkillFileByJump(tree, 'assets/readme.md', '../nope.md')).toBeNull();
      expect(findSkillFileByJump(tree, 'my-skill/SKILL.md', 'missing.md')).toBeNull();
    });

    it('绝对路径指向不存在的文件 → null', () => {
      expect(findSkillFileByJump(tree, 'my-skill/SKILL.md', '/nope.md')).toBeNull();
    });

    it('空树或空路径 → null', () => {
      expect(findSkillFileByJump([], 'assets/readme.md', '../my-skill/SKILL.md')).toBeNull();
      expect(findSkillFileByJump(tree, '', '../my-skill/SKILL.md')).toBeNull();
      expect(findSkillFileByJump(tree, 'assets/readme.md', '')).toBeNull();
    });
  });
});
