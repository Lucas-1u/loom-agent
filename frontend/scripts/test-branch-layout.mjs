/**
 * 分支树布局的纯函数单元测试
 *
 * 跑法：npm run test:branch
 * 覆盖：layoutBranchTree / edgePath
 *   · 根节点、子节点层级与 row 分配
 *   · DFS 顺序：同一父的子节点连续（连线不交叉的前提）
 *   · 脏数据（parentId 指向不存在的节点）当根处理，不静默丢弃
 *   · 深度/宽度/高度计算
 *   · 贝塞尔曲线端点：父右边缘 → 子左边缘
 */
import assert from "node:assert/strict";
import {
  layoutBranchTree,
  edgePath,
  BRANCH_COL_W,
  BRANCH_ROW_H,
  BRANCH_NODE_W,
} from "../.tmp/branchLayout.mjs";

let pass = 0;
let fail = 0;

function eq(actual, expected, label) {
  try {
    assert.deepEqual(actual, expected);
    pass += 1;
    console.log(`  [ok] ${label}`);
  } catch {
    fail += 1;
    console.log(`  [X]  ${label}\n       实际 ${JSON.stringify(actual)}\n       期望 ${JSON.stringify(expected)}`);
  }
}

function ok(cond, label) {
  eq(Boolean(cond), true, label);
}

const node = (id, parent, ts) => ({
  node_id: id,
  session_id: "s",
  task_id: `t_${id}`,
  parent_node_id: parent,
  parent_task_id: parent ? `t_${parent}` : null,
  from_seq: 2,
  label: id,
  summary: "",
  created_at: ts,
});

console.log("\n[BL] 分支树布局");

// 根 + 两个子 + 一个孙
const nodes = [
  node("a", null, 1),
  node("b", "a", 2),
  node("c", "a", 3),
  node("d", "b", 4),
];
const l = layoutBranchTree(nodes);
eq(l.placed.map((p) => `${p.node.node_id}@${p.depth}.${p.row}`),
   ["a@0.0", "b@1.1", "d@2.2", "c@1.3"],
   "★ DFS 顺序：子连续、孙紧跟父、不交叉");
eq(l.edges.length, 3, "★ 3 条派生关系");
eq(l.edges.map((e) => `${e.from.node.node_id}->${e.to.node.node_id}`),
   ["a->b", "b->d", "a->c"], "边的方向正确");
ok(l.width === 3 * BRANCH_COL_W + 16, `宽度按最大深度算（${l.width}）`);
ok(l.height === 4 * BRANCH_ROW_H, `高度按节点数算（${l.height}）`);

// 同一父的子节点按时间排序
const shuffled = [node("c", "a", 3), node("a", null, 1), node("b", "a", 2)];
const l2 = layoutBranchTree(shuffled);
eq(l2.placed.map((p) => p.node.node_id), ["a", "b", "c"], "★ 输入乱序也能按时间排好");

// 脏数据：parent 不存在 → 当根，不丢
const dirty = [node("x", "ghost", 1), node("y", null, 2)];
const l3 = layoutBranchTree(dirty);
eq(l3.placed.length, 2, "★★ 孤儿节点不丢失");
eq(l3.edges.length, 0, "孤儿不当作有父，不画假连线");

// 空输入
const l4 = layoutBranchTree([]);
eq(l4.placed.length, 0, "空树");
eq(l4.height, BRANCH_ROW_H, "空树高度不为 0（容器仍可渲染）");

// 贝塞尔端点
const p = edgePath(l.edges[0]);
ok(p.startsWith(`M ${BRANCH_NODE_W} ${BRANCH_ROW_H / 2}`), "★ 起点=父节点右边缘中点");
ok(p.includes(` ${BRANCH_COL_W} `), "★ 终点 x=子节点所在列");
ok(p.includes(" C "), "用三次贝塞尔（平滑曲线）");

console.log(`\n结果：${pass}/${pass + fail} 通过`);
process.exit(fail ? 1 : 0);
