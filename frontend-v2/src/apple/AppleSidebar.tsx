import {
  Button,
  ContextMenu,
  Menu,
  ScrollArea,
  SearchField,
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuAction,
  SidebarMenuBadge,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarTrigger,
  Spinner,
} from "glisse";
import {
  Cpu,
  MessageSquare,
  Moon,
  Plus,
  SlidersHorizontal,
  Sparkles,
  Sun,
  Trash2,
  Waves,
} from "lucide-react";
import { useMemo, useState } from "react";
import { useAtelier } from "../store/useAtelierStore";
import type { Session } from "../types/protocol";
import { isTaskActive, workspaceBasename } from "../utils/format";

interface AppleSidebarProps {
  theme: "light" | "dark";
  ambient: boolean;
  refraction: boolean;
  onToggleTheme: () => void;
  onToggleAmbient: () => void;
  onToggleRefraction: () => void;
  onNewSession: () => void;
  onRequestRename: (session: Session) => void;
  onRequestDelete: (session: Session) => void;
}

export function AppleSidebar({
  theme,
  ambient,
  refraction,
  onToggleTheme,
  onToggleAmbient,
  onToggleRefraction,
  onNewSession,
  onRequestRename,
  onRequestDelete,
}: AppleSidebarProps) {
  const { state, dispatch, enterDemoMode, connectLiveBackend } = useAtelier();
  const [query, setQuery] = useState("");

  const groupedSessions = useMemo(() => {
    const q = query.trim().toLowerCase();
    const filtered = state.sessions.filter(
      (s) => !q || s.title.toLowerCase().includes(q) || s.workspace.toLowerCase().includes(q),
    );
    const groups = new Map<string, Session[]>();
    for (const s of filtered) {
      const key = s.workspace || "默认工作区";
      const arr = groups.get(key) ?? [];
      arr.push(s);
      groups.set(key, arr);
    }
    return [...groups.entries()];
  }, [state.sessions, query]);

  const mcpConnected = state.mcp?.servers.filter((s) => s.state === "connected").length ?? 0;
  const mcpTotal = state.mcp?.servers.length ?? 0;

  return (
    <Sidebar
      aria-label="Loom 会话导航"
      value={state.activeSessionId}
      onValueChange={(id) => dispatch({ type: "SELECT_SESSION", sessionId: id })}
    >
      <SidebarHeader>
        <div className="flex items-center justify-between pl-1">
          <div className="flex items-center gap-2">
            <div
              className="flex h-[22px] w-[22px] items-center justify-center rounded-[7px]"
              style={{ background: "var(--ink-primary)" }}
            >
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                <path d="M8 5v14M12 5v14M16 5v14" stroke="var(--accent)" strokeWidth="1.8" strokeLinecap="round" />
                <path d="M5 9.5h14M5 14.5h14" stroke="var(--bg-surface-solid)" strokeWidth="2" strokeLinecap="round" />
              </svg>
            </div>
            <span className="apple-display text-[16px] font-semibold tracking-[-0.3px]" style={{ color: "var(--ink-primary)" }}>
              Loom
            </span>
          </div>
          <SidebarTrigger aria-label="收起或展开会话侧栏" />
        </div>

        <Button
          variant="filled"
          size="sm"
          icon={<Plus />}
          onClick={onNewSession}
          style={{ width: "100%" }}
        >
          新建会话
        </Button>

        <SearchField
          aria-label="搜索会话或工作区"
          size="sm"
          value={query}
          onValueChange={setQuery}
          placeholder="搜索会话或目录"
        />
      </SidebarHeader>

      <ScrollArea bar={130} foot={88}>
        <SidebarContent>
          {groupedSessions.length === 0 ? (
            <div className="px-3 py-8 text-center text-[12.5px]" style={{ color: "var(--ink-muted)" }}>
              暂无匹配会话
            </div>
          ) : (
            groupedSessions.map(([workspace, list]) => (
              <SidebarGroup key={workspace} collapsible defaultOpen>
                <SidebarGroupLabel>{workspaceBasename(workspace)}</SidebarGroupLabel>
                <SidebarGroupContent>
                  <SidebarMenu>
                    {list.map((s) => {
                      const tasks = state.tasksBySession[s.session_id] ?? [];
                      const running = tasks.some((t) => isTaskActive(t.status));
                      return (
                        <SidebarMenuItem key={s.session_id}>
                          <ContextMenu
                            aria-label={`会话 ${s.title} 操作`}
                            items={[
                              { label: "重命名会话", onSelect: () => onRequestRename(s) },
                              "separator",
                              { label: "删除会话", destructive: true, icon: <Trash2 />, onSelect: () => onRequestDelete(s) },
                            ]}
                          >
                            <SidebarMenuButton value={s.session_id} tooltip={s.title}>
                              {running ? <Spinner size="sm" aria-label="运行中" /> : <MessageSquare />}
                              <span className="truncate">{s.title || "未命名会话"}</span>
                            </SidebarMenuButton>
                          </ContextMenu>
                          {tasks.length > 0 && !running && (
                            <SidebarMenuBadge>{tasks.length}</SidebarMenuBadge>
                          )}
                          <SidebarMenuAction
                            showOnHover
                            aria-label={`删除 ${s.title}`}
                            onClick={(e) => {
                              e.stopPropagation();
                              onRequestDelete(s);
                            }}
                          >
                            <Trash2 />
                          </SidebarMenuAction>
                        </SidebarMenuItem>
                      );
                    })}
                  </SidebarMenu>
                </SidebarGroupContent>
              </SidebarGroup>
            ))
          )}
        </SidebarContent>
      </ScrollArea>

      <SidebarFooter>
        <div className="space-y-2 p-1">
          <div className="flex items-center justify-between px-1.5 text-[11.5px] font-mono-tabular">
            <button
              type="button"
              onClick={() => (state.demoMode ? void connectLiveBackend() : enterDemoMode())}
              className="inline-flex items-center gap-1.5 cursor-pointer hover:underline"
              style={{ color: state.streamStatus === "live" ? "var(--accent)" : "var(--ink-muted)" }}
            >
              <span
                className="h-1.5 w-1.5 rounded-full"
                style={{ background: state.streamStatus === "live" || state.streamStatus === "demo" ? "var(--accent)" : "var(--ink-muted)" }}
              />
              {state.streamStatus === "live" ? "Live SSE" : state.streamStatus === "demo" ? "Showcase" : "Offline"}
            </button>
            <button
              type="button"
              onClick={() => dispatch({ type: "TOGGLE_INSPECTOR", open: true, tab: "telemetry" })}
              className="inline-flex items-center gap-1 cursor-pointer hover:text-[var(--accent)]"
              style={{ color: "var(--ink-muted)" }}
            >
              <Cpu size={11} />
              MCP {mcpConnected}/{mcpTotal}
            </button>
          </div>

          <div className="flex items-center gap-1.5">
            <Button
              size="sm"
              icon={<SlidersHorizontal />}
              onClick={() => dispatch({ type: "SET_SETTINGS_OPEN", open: true })}
              style={{ flex: 1 }}
            >
              模型配置
            </Button>
            <Button
              size="sm"
              icon={theme === "light" ? <Moon /> : <Sun />}
              aria-label="切换浅色或深色外观"
              onClick={onToggleTheme}
            />
            <Menu
              aria-label="视觉与环境选项"
              align="end"
              items={[
                {
                  label: ambient ? "切为纯净素底" : "开启 Tahoe 柔光底景",
                  icon: <Sparkles />,
                  onSelect: onToggleAmbient,
                },
                {
                  label: refraction ? "关闭玻璃折射（性能模式）" : "开启液态玻璃折射",
                  icon: <Waves />,
                  onSelect: onToggleRefraction,
                },
                "separator",
                {
                  label: state.demoMode ? "连接本地真实后端" : "切入演示数据",
                  onSelect: () => (state.demoMode ? void connectLiveBackend() : enterDemoMode()),
                },
              ]}
            />
          </div>
        </div>
      </SidebarFooter>
    </Sidebar>
  );
}
