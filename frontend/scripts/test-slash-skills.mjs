/**
 * `/` 斜杠技能选择器纯函数单元测试
 *
 * 跑法：npm run test:slash
 */
import {
  detectSlashQuery,
  filterSkills,
  applySlashSkill,
  extractSelectedSkills,
  removeSelectedSkill,
} from "../.tmp/slashSkills.mjs";

const SKILLS = [
  {
    name: "solidworks-automation",
    description: "SolidWorks CAD 自动化技能，优先覆盖零件、孔槽、装配与导出。",
    source: "共享级",
    root: "C:/Users/11196/.agents/skills/solidworks-automation",
  },
  {
    name: "solidworks-mcp",
    description: "通过 MCP 工具操作 SolidWorks 建模与测量。",
    source: "用户级",
    root: "C:/Users/11196/.loom/skills/solidworks-mcp",
  },
  {
    name: "guizang-ppt-skill",
    description: "生成横向翻页网页版 PPT。",
    source: "共享级",
    root: "C:/Users/11196/.agents/skills/guizang-ppt-skill",
  },
];

let pass = 0;
let fail = 0;

function check(cond, label) {
  if (cond) {
    pass += 1;
    console.log(`  [ok] ${label}`);
  } else {
    fail += 1;
    console.log(`  [X]  ${label}`);
  }
}

console.log("\n[1] 触发检测 detectSlashQuery");
{
  const m1 = detectSlashQuery("/", 1);
  check(m1 && m1.start === 0 && m1.end === 1 && m1.query === "", "开头单独 `/` 触发");

  const m2 = detectSlashQuery("/auto", 5);
  check(m2 && m2.start === 0 && m2.end === 5 && m2.query === "auto", "开头 `/auto` 触发");

  const m3 = detectSlashQuery("请帮我 /sw", 7);
  check(m3 && m3.start === 4 && m3.end === 7 && m3.query === "sw", "空格后的 `/sw` 触发");

  const m4 = detectSlashQuery("http://127.0.0.1/api", 20);
  check(m4 === null, "URL 中的 `/` 不误触发");

  const m5 = detectSlashQuery("/solidworks-automation 画零件", 26);
  check(m5 === null, "已选技能后再输入空格与正文时不留在菜单内");
}

console.log("\n[2] 关键词筛选与排序 filterSkills");
{
  const r1 = filterSkills(SKILLS, "auto");
  check(r1.length === 1 && r1[0].name === "solidworks-automation", "`auto` 精准命中 solidworks-automation");

  const r2 = filterSkills(SKILLS, "automation solid");
  check(r2.length === 1 && r2[0].name === "solidworks-automation", "多词乱序 `automation solid` 也能命中");

  const r3 = filterSkills(SKILLS, "solidworks");
  check(r3.length === 2, "`solidworks` 命中两个 CAD 技能");

  const r4 = filterSkills(SKILLS, "");
  check(r4.length === 3, "空关键字返回全部技能");
}

console.log("\n[3] 选定插入与徽章提取/移除");
{
  const applied = applySlashSkill("/auto 画法兰", 0, 5, "solidworks-automation");
  check(
    applied.nextText === "/solidworks-automation 画法兰" && applied.nextCursor === 22,
    "替换 `/auto` 为 `/solidworks-automation `",
  );

  const appliedEnd = applySlashSkill("/auto", 0, 5, "solidworks-automation");
  check(
    appliedEnd.nextText === "/solidworks-automation " && appliedEnd.nextCursor === 23,
    "结尾自动补一个空格",
  );

  const picked = extractSelectedSkills("/solidworks-automation /solidworks-mcp 请建模", SKILLS);
  check(
    picked.map((s) => s.name).join(",") === "solidworks-automation,solidworks-mcp",
    "提取开头多个已选技能徽章",
  );

  const removed = removeSelectedSkill("/solidworks-automation /solidworks-mcp 请建模", "solidworks-automation");
  check(removed === "/solidworks-mcp 请建模", "移除第一个徽章保留后续技能与正文");

  const removedLast = removeSelectedSkill("/solidworks-automation 请建模", "solidworks-automation");
  check(removedLast === "请建模", "移除唯一徽章只剩正文");
}

console.log(`\n结果：${pass}/${pass + fail} 通过`);
if (fail) process.exit(1);
