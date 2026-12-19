import { useState } from "react";
import { useResource } from "../lib/useResource";
import { api } from "../lib/api";
import { Chip, ErrorState, Loading, ViewHead, EmptyState } from "../components/ui";

export function SkillsView() {
  const skills = useResource(() => api.skills(), []);
  const [selectedSkill, setSelectedSkill] = useState<{ name: string; body: string } | null>(null);

  const list = skills.data?.skills ?? [];
  const agentSkills = skills.data?.agent_skills ?? [];

  async function openAgentSkill(name: string) {
    if (selectedSkill?.name === name) {
      setSelectedSkill(null);
      return;
    }
    const detail = await api.agentSkill(name);
    setSelectedSkill({ name: detail.name, body: detail.body });
  }

  return (
    <div className="view-inner">
      <ViewHead eyebrow="What SAGE can do" title="Skills">
        Installed skills have a working executor and can be called by a plan. Catalog-only definitions are shown
        as such — they are never presented as operational.
      </ViewHead>

      {skills.loading ? <Loading /> : null}
      {skills.error ? <ErrorState message={skills.error} onRetry={skills.reload} /> : null}

      {!skills.loading && !skills.error && list.length === 0 ? (
        <EmptyState title="No skills reported by the registry">
          The skill registry answered but returned nothing. Install a skill from the marketplace to populate this
          view.
        </EmptyState>
      ) : null}

      {list.length ? (
        <div className="grid-cards">
          {list.map((skill) => {
            const operational = skill.enabled !== false && Boolean(skill.executor);
            return (
              <article className="card" key={`${skill.skill_id || skill.name}-${skill.category || ""}`}>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                  <h3>{skill.name}</h3>
                  <Chip tone={operational ? "ok" : "warn"}>{operational ? "operational" : "catalog only"}</Chip>
                </div>
                <p>{skill.description || "No description recorded."}</p>
                <div className="card-foot">
                  {skill.category ? <Chip>{skill.category}</Chip> : null}
                  {skill.assigned_model ? <Chip tone="accent">{skill.assigned_model}</Chip> : null}
                  {skill.installed === false ? <Chip>not installed</Chip> : null}
                </div>
              </article>
            );
          })}
        </div>
      ) : null}

      {agentSkills.length ? (
        <section style={{ marginTop: 24 }}>
          <h3 style={{ marginBottom: 8 }}>Agent Skills (SKILL.md)</h3>
          <div className="grid-cards">
            {agentSkills.map((s) => (
              <article className="card" key={s.name}>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                  <h3>{s.name}</h3>
                  <Chip tone="accent">lazy loaded</Chip>
                </div>
                <p>{s.description}</p>
                <div className="card-foot">
                  <button type="button" className="btn btn-ghost" onClick={() => void openAgentSkill(s.name)}>
                    {selectedSkill?.name === s.name ? "Hide details" : "Inspect SKILL.md"}
                  </button>
                </div>
                {selectedSkill?.name === s.name ? (
                  <pre className="mono-sm" style={{ whiteSpace: "pre-wrap", marginTop: 8 }}>
                    {selectedSkill.body}
                  </pre>
                ) : null}
              </article>
            ))}
          </div>
        </section>
      ) : null}
    </div>
  );
}
