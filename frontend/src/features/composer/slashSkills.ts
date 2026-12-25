import type { SkillItem } from "../../services/api";

export interface SlashMatch {
  /** `/` 字符在文本中的下标（含 `/`） */
  start: number;
  /** 光标当前位置（替换区间右端） */
  end: number;
  /** `/` 后面已经输入的关键字 */
  query: string;
}

const LEADING_SLASH_RE = /^\/([A-Za-z0-9][A-Za-z0-9._-]{0,63})(?=\s|$)/;

/**
 * 检测光标处是否正在输入 `/skill` 触发词：
 * 仅当 `/` 位于文本开头或紧跟空白字符后，且 `/` 与光标之间没有空白时命中。
 */
export function detectSlashQuery(text: string, cursorPos: number): SlashMatch | null {
  const pos = Math.max(0, Math.min(cursorPos, text.length));
  const before = text.slice(0, pos);
  const slashIdx = before.lastIndexOf("/");
  if (slashIdx < 0) return null;

  if (slashIdx > 0 && !/\s/.test(before[slashIdx - 1])) {
    return null;
  }

  const query = before.slice(slashIdx + 1);
  if (/\s/.test(query)) {
    return null;
  }

  return { start: slashIdx, end: pos, query };
}

/**
 * 按关键字过滤并排序技能（支持子串及多词模糊匹配，例如 `automation solid`）。
 */
export function filterSkills(skills: SkillItem[], query: string): SkillItem[] {
  const q = query.trim().toLowerCase();
  if (!q) {
    return [...skills].sort((a, b) => a.name.localeCompare(b.name));
  }

  const tokens = q.split(/[\s_-]+/).filter(Boolean);
  const scored: Array<{ skill: SkillItem; score: number }> = [];

  for (const s of skills) {
    const name = s.name.toLowerCase();
    const desc = (s.description || "").toLowerCase();
    const hay = `${name} ${name.replace(/[-_.]/g, " ")} ${desc}`;

    if (!tokens.every((t) => hay.includes(t))) continue;

    let score = 3;
    if (name.startsWith(q)) score = 0;
    else if (name.includes(q)) score = 1;
    else if (tokens.every((t) => name.includes(t))) score = 2;

    scored.push({ skill: s, score });
  }

  scored.sort((a, b) => a.score - b.score || a.skill.name.localeCompare(b.skill.name));
  return scored.map((x) => x.skill);
}

/**
 * 用选中的 `/<skillName> ` 替换当前正在输入的 `/query` 片段。
 */
export function applySlashSkill(
  text: string,
  start: number,
  end: number,
  skillName: string,
): { nextText: string; nextCursor: number } {
  const before = text.slice(0, start);
  const after = text.slice(end);
  const needsSpace = after.length === 0 || !/^\s/.test(after);
  const inserted = `/${skillName}${needsSpace ? " " : ""}`;
  return {
    nextText: before + inserted + after,
    nextCursor: before.length + inserted.length,
  };
}

/**
 * 提取文本开头已选中的技能（规则与后端 `parse_slash_skills` 对齐）。
 */
export function extractSelectedSkills(text: string, skills: SkillItem[]): SkillItem[] {
  if (!text || skills.length === 0) return [];

  const byLower = new Map<string, SkillItem>();
  for (const s of skills) {
    byLower.set(s.name.toLowerCase(), s);
  }

  const picked: SkillItem[] = [];
  const seen = new Set<string>();
  let rest = text.trimStart();

  while (true) {
    const m = LEADING_SLASH_RE.exec(rest);
    if (!m) break;
    const hit = byLower.get(m[1].toLowerCase());
    if (!hit) break;
    if (!seen.has(hit.name)) {
      seen.add(hit.name);
      picked.push(hit);
    }
    rest = rest.slice(m[0].length).trimStart();
  }

  return picked;
}

/**
 * 从文本开头移除指定的 `/<skillName>` 徽章。
 */
export function removeSelectedSkill(text: string, skillName: string): string {
  const target = skillName.toLowerCase();
  const kept: string[] = [];
  let rest = text.trimStart();
  let removed = false;

  while (true) {
    const m = LEADING_SLASH_RE.exec(rest);
    if (!m) break;
    if (!removed && m[1].toLowerCase() === target) {
      removed = true;
    } else {
      kept.push(m[0]);
    }
    rest = rest.slice(m[0].length).trimStart();
  }

  if (kept.length === 0) return rest;
  return rest ? `${kept.join(" ")} ${rest}` : `${kept.join(" ")} `;
}
