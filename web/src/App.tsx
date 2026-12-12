import { useEffect } from "react";
import type { ReactElement } from "react";
import { useApp, type ViewId } from "./store/appStore";
import { Sidebar } from "./components/Sidebar";
import { TopBar } from "./components/TopBar";
import { Inspector } from "./components/Inspector";
import { ChatView } from "./views/ChatView";
import { AgentsView } from "./views/AgentsView";
import { SkillsView } from "./views/SkillsView";
import { ModelsView } from "./views/ModelsView";
import { WorkflowsView } from "./views/WorkflowsView";
import { TasksView } from "./views/TasksView";
import { ArtifactsView } from "./views/ArtifactsView";
import { SchedulesView } from "./views/SchedulesView";
import { MemoryView } from "./views/MemoryView";
import { CapabilitiesView } from "./views/CapabilitiesView";
import { ConnectionsView } from "./views/ConnectionsView";
import { ProposalsView } from "./views/ProposalsView";
import { SetupView } from "./views/SetupView";
import { SettingsView } from "./views/SettingsView";

const VIEWS: Record<ViewId, () => ReactElement> = {
  chat: ChatView,
  agents: AgentsView,
  skills: SkillsView,
  models: ModelsView,
  workflows: WorkflowsView,
  tasks: TasksView,
  artifacts: ArtifactsView,
  schedules: SchedulesView,
  memory: MemoryView,
  capabilities: CapabilitiesView,
  connections: ConnectionsView,
  proposals: ProposalsView,
  setup: SetupView,
  settings: SettingsView,
};

function viewFromHash(): ViewId {
  const raw = window.location.hash.replace(/^#\/?/, "").split("?")[0];
  return (Object.keys(VIEWS) as ViewId[]).includes(raw as ViewId) ? (raw as ViewId) : "chat";
}

export default function App() {
  const view = useApp((s) => s.view);
  const setView = useApp((s) => s.setView);
  const collapsed = useApp((s) => s.collapsed);
  const drawerOpen = useApp((s) => s.drawerOpen);
  const setDrawer = useApp((s) => s.setDrawer);
  const inspectorOpen = useApp((s) => s.inspectorOpen);
  const activity = useApp((s) => s.activity);
  const approvals = useApp((s) => s.approvals);
  const streaming = useApp((s) => s.streaming);
  const bootstrap = useApp((s) => s.bootstrap);
  const refreshApprovals = useApp((s) => s.refreshApprovals);

  useEffect(() => {
    void bootstrap();
    const timer = window.setInterval(() => void refreshApprovals(), 15_000);
    return () => window.clearInterval(timer);
  }, [bootstrap, refreshApprovals]);

  // Hash routing keeps deep links and the back button working.
  useEffect(() => {
    const apply = () => setView(viewFromHash());
    if (!window.location.hash) window.location.hash = "#/chat";
    apply();
    window.addEventListener("hashchange", apply);
    return () => window.removeEventListener("hashchange", apply);
  }, [setView]);

  useEffect(() => {
    const target = `#/${view}`;
    if (window.location.hash !== target) window.history.replaceState(null, "", target);
  }, [view]);

  const Current = VIEWS[view];
  const showInspector = inspectorOpen;

  return (
    <div className="app" data-collapsed={collapsed} data-drawer={drawerOpen ? "open" : "closed"}>
      <Sidebar />
      <button type="button" className="scrim" aria-label="Close navigation" onClick={() => setDrawer(false)} />
      <div className="shell">
        <TopBar />
        <div className="shell-body">
          <main className="shell-main" id="main">
            {view === "chat" ? (
              <ChatView />
            ) : (
              <div className="view">
                <Current />
              </div>
            )}
          </main>
          {showInspector && (activity.length > 0 || approvals.length > 0 || streaming) ? <Inspector /> : null}
        </div>
      </div>
    </div>
  );
}
