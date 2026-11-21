import { useId, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { Link, useNavigate, useParams } from "react-router";
import {
  useArchiveProject,
  useCreateProject,
  useProject,
  useProjects,
  useUnarchiveProject,
  useUpdateProject,
} from "../api/projectQueries";
import type { Project, ProjectCreateInput, ProjectStatus as ProjectState, ProjectUpdateInput } from "../api/client";
import { ResearchHub } from "./ResearchHub";

const FORMAT_LABEL: Record<NonNullable<Project["default_format"]>, string> = {
  short: "Short",
  long_form: "Long-form",
};

function ProjectStatus({ project }: { project: Project }) {
  return (
    <span className={`badge ${project.status === "active" ? "badge-ok" : "badge-neutral"}`}>
      {project.status === "active" ? "Active" : "Archived"}
    </span>
  );
}

function dateLabel(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(date);
}

function ProjectCard({ project }: { project: Project }) {
  return (
    <article className="project-card">
      <div className="project-card-top">
        <span className="project-mark" aria-hidden="true">{project.name.slice(0, 1).toUpperCase()}</span>
        <ProjectStatus project={project} />
      </div>
      <div className="project-card-copy">
        <p className="panel-kicker">{project.origin === "legacy_unresolved" ? "Imported history" : "Project"}</p>
        <h2><Link to={`/research/projects/${encodeURIComponent(project.id)}`}>{project.name}</Link></h2>
        <p className="muted project-card-date">Updated {dateLabel(project.updated_at)}</p>
      </div>
      <div className="project-card-meta">
        <span>{project.default_format ? FORMAT_LABEL[project.default_format] : "Format not set"}</span>
        <span>{project.default_language ?? "Language not set"}</span>
      </div>
      <Link className="project-open-link" to={`/research/projects/${encodeURIComponent(project.id)}`}>
        Open workspace <span aria-hidden="true">→</span>
      </Link>
    </article>
  );
}

function CreateProjectDialog({ onClose }: { onClose: () => void }) {
  const nameId = useId();
  const formatId = useId();
  const languageId = useId();
  const nameRef = useRef<HTMLInputElement>(null);
  const navigate = useNavigate();
  const create = useCreateProject();
  const [name, setName] = useState("");
  const [format, setFormat] = useState<ProjectCreateInput["default_format"]>(null);
  const [language, setLanguage] = useState("");
  const languageValid = language === "" || /^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$/.test(language);

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmed = name.trim();
    if (!trimmed || trimmed.length > 200 || !languageValid) return;
    const body: ProjectCreateInput = {
      name: trimmed,
      default_format: format || null,
      default_language: language.trim() || null,
    };
    create.mutate(body, { onSuccess: (project) => navigate(`/research/projects/${encodeURIComponent(project.id)}`) });
  };

  const keyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape" && !create.isPending) onClose();
  };

  return (
    <div className="dialog-backdrop" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}>
      <div className="dialog project-dialog" role="dialog" aria-modal="true" aria-labelledby="create-project-title" onKeyDown={keyDown}>
        <div className="dialog-heading">
          <div>
            <p className="eyebrow">New workspace</p>
            <h2 id="create-project-title">Create a project</h2>
          </div>
          <button type="button" className="icon-button" aria-label="Close dialog" onClick={onClose} disabled={create.isPending}>×</button>
        </div>
        <p className="muted">Set up a place for GTA VI research, sources and production planning.</p>
        <form className="project-form" onSubmit={submit}>
          <label htmlFor={nameId}>Project name <span aria-hidden="true">*</span></label>
          <input
            ref={nameRef}
            id={nameId}
            autoFocus
            required
            maxLength={200}
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="e.g. Vice City vehicle rumors"
          />
          <div className="project-form-grid">
            <div>
              <label htmlFor={formatId}>Default format</label>
              <select id={formatId} value={format ?? ""} onChange={(event) => setFormat((event.target.value || null) as ProjectCreateInput["default_format"])}>
                <option value="">No default</option>
                <option value="short">Short</option>
                <option value="long_form">Long-form</option>
              </select>
            </div>
            <div>
              <label htmlFor={languageId}>Default language</label>
              <input
                id={languageId}
                maxLength={35}
                value={language}
                onChange={(event) => setLanguage(event.target.value)}
                placeholder="en or en-US"
                aria-invalid={!languageValid}
                aria-describedby={!languageValid ? `${languageId}-error` : undefined}
              />
              {!languageValid && <span id={`${languageId}-error`} className="field-error">Use a language tag such as en or en-US.</span>}
            </div>
          </div>
          {create.error && <p className="error" role="alert">Project could not be created: {create.error.message}</p>}
          <div className="dialog-actions">
            <button type="button" onClick={onClose} disabled={create.isPending}>Cancel</button>
            <button className="primary" type="submit" disabled={create.isPending || !name.trim() || !languageValid}>
              {create.isPending ? "Creating…" : "Create project"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

export function ProjectsPage() {
  const [status, setStatus] = useState<ProjectState | "all">("active");
  const [cursor, setCursor] = useState<string | undefined>();
  const [history, setHistory] = useState<Array<string | undefined>>([]);
  const [creating, setCreating] = useState(false);
  const projects = useProjects(status, cursor);

  const changeStatus = (next: ProjectState | "all") => {
    setStatus(next);
    setCursor(undefined);
    setHistory([]);
  };

  return (
    <section className="projects-page">
      <div className="page-heading">
        <div>
          <p className="eyebrow">Research &amp; planning</p>
          <h1>Projects</h1>
          <p className="page-subtitle">Each project keeps its research context, source records and production decisions together.</p>
        </div>
        <button className="primary" type="button" onClick={() => setCreating(true)}>＋ New project</button>
      </div>

      <div className="project-index-toolbar">
        <div className="project-filter" role="group" aria-label="Filter projects by status">
          {(["active", "archived", "all"] as const).map((value) => (
            <button key={value} type="button" className={status === value ? "selected" : ""} aria-pressed={status === value} onClick={() => changeStatus(value)}>
              {value === "all" ? "All projects" : value === "active" ? "Active" : "Archived"}
            </button>
          ))}
        </div>
        <span className="section-caption">Project details use public workspace links</span>
      </div>

      {projects.isError && (
        <div className="panel state-panel" role="alert">
          <span className="state-symbol state-symbol-error">!</span>
          <h2>Projects are unavailable</h2>
          <p className="muted">The project service did not respond. Your work has not been changed.</p>
          <button type="button" onClick={() => void projects.refetch()} disabled={projects.isFetching}>Try again</button>
        </div>
      )}
      {projects.isPending && (
        <div className="project-grid" aria-label="Loading projects" aria-busy="true">
          {[0, 1, 2].map((item) => <div className="project-skeleton" key={item} />)}
        </div>
      )}
      {projects.data && projects.data.projects.length === 0 && (
        <div className="panel state-panel">
          <span className="state-symbol" aria-hidden="true">◇</span>
          <h2>{status === "archived" ? "No archived projects" : status === "active" ? "No active projects yet" : "No projects yet"}</h2>
          <p className="muted">Create a project to begin organizing a GTA VI topic and its production material.</p>
          {status !== "archived" && <button type="button" className="primary" onClick={() => setCreating(true)}>Create your first project</button>}
        </div>
      )}
      {projects.data && projects.data.projects.length > 0 && (
        <div className="project-grid">
          {projects.data.projects.map((project) => <ProjectCard key={project.id} project={project} />)}
        </div>
      )}
      {projects.isFetching && !projects.isPending && <p className="muted project-refresh" role="status">Refreshing project list…</p>}

      <div className="actions project-pagination">
        <button type="button" disabled={history.length === 0 || projects.isFetching} onClick={() => {
          const next = history.at(-1);
          setHistory((items) => items.slice(0, -1));
          setCursor(next);
        }}>Newer</button>
        <span className="section-caption">Page {history.length + 1}</span>
        <button type="button" disabled={!projects.data?.next_cursor || projects.isFetching} onClick={() => {
          const next = projects.data?.next_cursor;
          if (next) {
            setHistory((items) => [...items, cursor]);
            setCursor(next);
          }
        }}>Older</button>
      </div>
      {creating && <CreateProjectDialog onClose={() => setCreating(false)} />}
    </section>
  );
}

function ProjectDefaultsForm({ project }: { project: Project }) {
  const update = useUpdateProject();
  const nameId = useId();
  const formatId = useId();
  const languageId = useId();
  const [name, setName] = useState(project.name);
  const [format, setFormat] = useState(project.default_format ?? "");
  const [language, setLanguage] = useState(project.default_language ?? "");
  const languageValid = language === "" || /^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$/.test(language);

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmed = name.trim();
    if (!trimmed || trimmed.length > 200 || !languageValid) return;
    const body: ProjectUpdateInput = {
      expected_version: project.version,
      name: trimmed,
      default_format: format ? format as ProjectUpdateInput["default_format"] : null,
      default_language: language.trim() || null,
    };
    update.mutate({ id: project.id, body });
  };

  const changed = name.trim() !== project.name || (format || null) !== project.default_format || (language.trim() || null) !== project.default_language;

  return (
    <form className="project-form project-settings-form" onSubmit={submit}>
      <div className="panel-header">
        <div>
          <span className="panel-kicker">Workspace setup</span>
          <h2>Project details</h2>
        </div>
        <span className="section-caption">Revision {project.version}</span>
      </div>
      <label htmlFor={nameId}>Project name</label>
      <input id={nameId} maxLength={200} value={name} onChange={(event) => setName(event.target.value)} required disabled={project.status === "archived"} />
      <div className="project-form-grid">
        <div>
          <label htmlFor={formatId}>Default format</label>
          <select id={formatId} value={format} onChange={(event) => setFormat(event.target.value)} disabled={project.status === "archived"}>
            <option value="">No default</option>
            <option value="short">Short</option>
            <option value="long_form">Long-form</option>
          </select>
        </div>
        <div>
          <label htmlFor={languageId}>Default language</label>
          <input id={languageId} maxLength={35} value={language} onChange={(event) => setLanguage(event.target.value)} placeholder="en or en-US" disabled={project.status === "archived"} aria-invalid={!languageValid} />
          {!languageValid && <span className="field-error">Use a valid tag such as en-US.</span>}
        </div>
      </div>
      {project.status === "archived" && <p className="warning">Archived projects are read-only. Unarchive the project before editing it.</p>}
      {update.error && (
        <div className="inline-alert" role="alert">
          <strong>{update.error instanceof Error && "status" in update.error && update.error.status === 409 ? "Project changed elsewhere" : "Could not save changes"}</strong>
          <span>{update.error instanceof Error && "status" in update.error && update.error.status === 409
            ? "The project version is out of date or the project was archived. Reload the latest version before trying again."
            : update.error.message}</span>
          {update.error instanceof Error && "status" in update.error && update.error.status === 409 && (
            <button type="button" onClick={() => void update.reset()}>Dismiss</button>
          )}
        </div>
      )}
      {update.isSuccess && <p className="success" role="status">Project details saved.</p>}
      <div className="actions">
        <button className="primary" type="submit" disabled={update.isPending || !changed || !name.trim() || !languageValid || project.status === "archived"}>
          {update.isPending ? "Saving…" : "Save changes"}
        </button>
      </div>
    </form>
  );
}

function ArchiveAction({ project }: { project: Project }) {
  const archive = useArchiveProject();
  const unarchive = useUnarchiveProject();
  const [confirming, setConfirming] = useState(false);
  const mutation = project.status === "active" ? archive : unarchive;
  const action = project.status === "active" ? "archive" : "unarchive";

  return (
    <div className="archive-action">
      {!confirming ? (
        <button className={action === "archive" ? "danger" : ""} type="button" onClick={() => setConfirming(true)}>
          {action === "archive" ? "Archive project" : "Unarchive project"}
        </button>
      ) : (
        <div className="confirm-inline" role="group" aria-label={`Confirm ${action}`}>
          <span>{action === "archive" ? "Archive this project? Nothing will be deleted." : "Restore this project to active workspaces?"}</span>
          <button type="button" onClick={() => setConfirming(false)} disabled={mutation.isPending}>Keep project</button>
          <button type="button" className={action === "archive" ? "danger" : "primary"} disabled={mutation.isPending} onClick={() => {
            mutation.mutate({ id: project.id, body: { expected_version: project.version } }, { onSuccess: () => setConfirming(false) });
          }}>{mutation.isPending ? "Updating…" : `Confirm ${action}`}</button>
        </div>
      )}
      {mutation.error && <p className="error" role="alert">The project could not be {action}d: {mutation.error.message}</p>}
    </div>
  );
}

export function ProjectWorkspacePage() {
  const { projectId = "" } = useParams();
  const project = useProject(projectId);

  if (project.isError) {
    return (
      <section>
        <p><Link to="/research">← Projects</Link></p>
        <div className="panel state-panel" role="alert">
          <span className="state-symbol state-symbol-error">!</span>
          <h1>Project unavailable</h1>
          <p className="muted">This project could not be loaded. It may have been moved or the local API may be offline.</p>
          <div className="actions"><button type="button" onClick={() => void project.refetch()}>Try again</button><Link className="button" to="/research">Back to projects</Link></div>
        </div>
      </section>
    );
  }
  if (project.isPending || !project.data) return <p className="muted" role="status">Loading project workspace…</p>;

  const data = project.data;
  return (
    <section className="project-workspace">
      <p className="breadcrumb-back"><Link to="/research">← Projects</Link><span>/</span> Project workspace</p>
      <div className="page-heading project-heading">
        <div>
          <p className="eyebrow">{data.origin === "legacy_unresolved" ? "Imported project history" : "Project workspace"}</p>
          <h1>{data.name}</h1>
          <p className="page-subtitle">Organize the research and production context for this GTA VI topic.</p>
        </div>
        <div className="project-heading-status"><ProjectStatus project={data} /><ArchiveAction project={data} /></div>
      </div>

      <div className="project-metrics" aria-label="Project activity">
        <article className="project-metric"><span className="panel-kicker">Background jobs</span><strong>{data.job_count.toLocaleString()}</strong><span className="muted">linked to this project</span></article>
        <article className="project-metric"><span className="panel-kicker">AI usage records</span><strong>{data.ai_usage_count.toLocaleString()}</strong><span className="muted">historical requests</span></article>
        <article className="project-metric"><span className="panel-kicker">Default format</span><strong>{data.default_format ? FORMAT_LABEL[data.default_format] : "Not set"}</strong><span className="muted">used by future planning</span></article>
        <article className="project-metric"><span className="panel-kicker">Language</span><strong>{data.default_language ?? "Not set"}</strong><span className="muted">project default</span></article>
      </div>

      <div className="project-workspace-grid">
        <section className="panel project-edit-panel"><ProjectDefaultsForm key={`${data.id}:${data.version}`} project={data} /></section>
      </div>
      <ResearchHub project={data} />
      <div className="project-footnote">Created {dateLabel(data.created_at)} · Updated {dateLabel(data.updated_at)}</div>
    </section>
  );
}
