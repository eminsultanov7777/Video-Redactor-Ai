import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router";
import {
  useAdmitSource,
  useCaptureSnapshot,
  useCreateProject,
  useProject,
  useProjects,
  useSnapshotContent,
  useSnapshotIntegrity,
  useSnapshots,
  useSource,
  useSources,
  type SourceAdmitIn,
} from "../../api/researchQueries";

const CATEGORIES: SourceAdmitIn["source_category"][] = ["official", "licensed", "user_provided", "secondary", "unknown"];
const CONTENT_TYPES: SourceAdmitIn["snapshot"]["content_type"][] = [
  "text/plain",
  "text/markdown",
  "text/html",
  "application/json",
];

const orNull = (value: string) => (value.trim() === "" ? null : value.trim());
const when = (value: string | null | undefined) => (value ? new Date(value).toLocaleString() : "—");

/** Research Hub, M3.0-B: choose a project; its admitted sources are listed and new ones admitted. */
export function ResearchPage() {
  const projects = useProjects();
  const create = useCreateProject();
  const [name, setName] = useState("");

  const submit = (event: FormEvent) => {
    event.preventDefault();
    create.mutate(name, { onSuccess: () => setName("") });
  };

  return (
    <section>
      <h1>Research Hub</h1>
      <p className="muted">
        Sources are admitted manually: you paste the captured content, and nothing is fetched from the internet.
      </p>
      <h2>Projects</h2>
      {projects.isPending && <p className="muted">Loading projects…</p>}
      {projects.isError && <p className="error">Projects are unavailable: {projects.error.message}</p>}
      {projects.data && projects.data.projects.length === 0 && <p className="muted">No active projects yet.</p>}
      <ul className="plain">
        {projects.data?.projects.map((project) => (
          <li key={project.id}>
            <Link to={`/research/projects/${project.id}`}>{project.name}</Link>
          </li>
        ))}
      </ul>
      <form onSubmit={submit} className="actions" aria-label="Create project">
        <label>
          New project name <input value={name} onChange={(event) => setName(event.target.value)} required />
        </label>
        <button type="submit" disabled={create.isPending || name.trim() === ""}>
          Create project
        </button>
      </form>
      {create.isError && <p className="error">{create.error.message}</p>}
    </section>
  );
}

export function ProjectSourcesPage() {
  const { projectId = "" } = useParams();
  const project = useProject(projectId);
  const sources = useSources(projectId);
  return (
    <section>
      <p>
        <Link to="/research">← Projects</Link>
      </p>
      <h1>{project.data?.name ?? "Project"}</h1>
      {project.isError && <p className="error">{project.error.message}</p>}
      <h2>Sources</h2>
      {sources.isPending && <p className="muted">Loading sources…</p>}
      {sources.isError && <p className="error">Sources are unavailable: {sources.error.message}</p>}
      {sources.data && sources.data.sources.length === 0 && <p className="muted">No sources admitted yet.</p>}
      {sources.data && sources.data.sources.length > 0 && (
        <table aria-label="Sources">
          <thead>
            <tr>
              <th>Title</th>
              <th>Category</th>
              <th>Status</th>
              <th>Admitted</th>
            </tr>
          </thead>
          <tbody>
            {sources.data.sources.map((source) => (
              <tr key={source.id}>
                <td>
                  <Link to={`/research/sources/${source.id}`}>{source.title}</Link>
                </td>
                <td>{source.source_category}</td>
                <td>{source.status}</td>
                <td>{when(source.created_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {project.data?.status === "archived" ? (
        <p className="muted">This project is archived; new sources cannot be admitted.</p>
      ) : (
        <AdmitForm projectId={projectId} />
      )}
    </section>
  );
}

function AdmitForm({ projectId }: { projectId: string }) {
  const admit = useAdmitSource(projectId);
  const [form, setForm] = useState({
    title: "",
    url: "",
    category: "official" as SourceAdmitIn["source_category"],
    publisher: "",
    author: "",
    publishedOn: "",
    contentType: "text/plain" as SourceAdmitIn["snapshot"]["content_type"],
    content: "",
  });
  const set = (field: keyof typeof form) => (event: { target: { value: string } }) =>
    setForm((current) => ({ ...current, [field]: event.target.value }));

  const submit = (event: FormEvent) => {
    event.preventDefault();
    admit.mutate(
      {
        title: form.title,
        source_category: form.category,
        url: orNull(form.url),
        publisher: orNull(form.publisher),
        author: orNull(form.author),
        published_on: orNull(form.publishedOn),
        snapshot: { content: form.content, content_type: form.contentType },
      },
      { onSuccess: () => setForm((current) => ({ ...current, title: "", url: "", content: "" })) },
    );
  };

  return (
    <form onSubmit={submit} aria-label="Admit source" className="stack">
      <h2>Admit a source</h2>
      <label>
        Title <input value={form.title} onChange={set("title")} required maxLength={300} />
      </label>
      <label>
        URL (reference only, never fetched) <input value={form.url} onChange={set("url")} maxLength={2048} />
      </label>
      <label>
        Category{" "}
        <select value={form.category} onChange={set("category")}>
          {CATEGORIES.map((category) => (
            <option key={category}>{category}</option>
          ))}
        </select>
      </label>
      <label>
        Publisher <input value={form.publisher} onChange={set("publisher")} maxLength={300} />
      </label>
      <label>
        Author <input value={form.author} onChange={set("author")} maxLength={300} />
      </label>
      <label>
        Published on <input type="date" value={form.publishedOn} onChange={set("publishedOn")} />
      </label>
      <label>
        Content type{" "}
        <select value={form.contentType} onChange={set("contentType")}>
          {CONTENT_TYPES.map((type) => (
            <option key={type}>{type}</option>
          ))}
        </select>
      </label>
      <label>
        Captured content <textarea value={form.content} onChange={set("content")} required rows={8} />
      </label>
      <button type="submit" disabled={admit.isPending}>
        {admit.isPending ? "Admitting…" : "Admit source"}
      </button>
      {admit.isError && <p className="error">{admit.error.message}</p>}
      {admit.isSuccess && <p className="muted">Source admitted with snapshot version 1.</p>}
    </form>
  );
}

export function SourceDetailPage() {
  const { sourceId = "" } = useParams();
  const source = useSource(sourceId);
  const snapshots = useSnapshots(sourceId);
  const [selected, setSelected] = useState<string | null>(null);
  const data = source.data;

  return (
    <section>
      {data && (
        <p>
          <Link to={`/research/projects/${data.project_id}`}>← Sources</Link>
        </p>
      )}
      <h1>{data?.title ?? "Source"}</h1>
      {source.isError && <p className="error">{source.error.message}</p>}
      {data && (
        <dl aria-label="Provenance">
          <dt>URL</dt>
          <dd>{data.url ?? "—"}</dd>
          <dt>Category</dt>
          <dd>{data.source_category}</dd>
          <dt>Publisher</dt>
          <dd>{data.publisher ?? "unknown"}</dd>
          <dt>Author</dt>
          <dd>{data.author ?? "unknown"}</dd>
          <dt>Published on</dt>
          <dd>{data.published_on ?? "unknown"}</dd>
          <dt>Status</dt>
          <dd>{data.status}</dd>
        </dl>
      )}
      <h2>Snapshots</h2>
      {snapshots.isError && <p className="error">{snapshots.error.message}</p>}
      {snapshots.data && (
        <table aria-label="Snapshots">
          <thead>
            <tr>
              <th>Version</th>
              <th>Captured</th>
              <th>Type</th>
              <th>Bytes</th>
              <th>SHA-256</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {snapshots.data.snapshots.map((snapshot) => (
              <tr key={snapshot.id}>
                <td>{snapshot.version}</td>
                <td>{when(snapshot.captured_at)}</td>
                <td>{snapshot.content_type}</td>
                <td>{snapshot.size_bytes}</td>
                <td>
                  <code>{snapshot.sha256}</code>
                </td>
                <td>
                  <button type="button" onClick={() => setSelected(snapshot.id)}>
                    Inspect v{snapshot.version}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {selected && <SnapshotInspector snapshotId={selected} />}
      {data?.status === "active" && <CaptureForm sourceId={sourceId} />}
      {data?.status === "archived" && <p className="muted">This source is archived; new snapshots are blocked.</p>}
    </section>
  );
}

function SnapshotInspector({ snapshotId }: { snapshotId: string }) {
  const integrity = useSnapshotIntegrity(snapshotId);
  const content = useSnapshotContent(snapshotId);
  return (
    <article aria-label="Snapshot inspector">
      <h3>Integrity</h3>
      {integrity.isPending && <p className="muted">Verifying…</p>}
      {integrity.data?.status === "verified" && <p>Verified: the stored bytes match the recorded SHA-256.</p>}
      {integrity.data?.status === "mismatch" && (
        <p className="error">
          Integrity mismatch: recorded {integrity.data.recorded_sha256}, computed {integrity.data.computed_sha256}.
        </p>
      )}
      <h3>Captured content</h3>
      {content.isError && <p className="error">{content.error.message}</p>}
      {/* Untrusted source text: rendered as plain text only, never as HTML. */}
      {content.data && <pre className="snapshot-content">{content.data.content}</pre>}
    </article>
  );
}

function CaptureForm({ sourceId }: { sourceId: string }) {
  const capture = useCaptureSnapshot(sourceId);
  const [content, setContent] = useState("");
  const [contentType, setContentType] = useState<SourceAdmitIn["snapshot"]["content_type"]>("text/plain");
  const submit = (event: FormEvent) => {
    event.preventDefault();
    capture.mutate({ content, content_type: contentType }, { onSuccess: () => setContent("") });
  };
  return (
    <form onSubmit={submit} aria-label="Capture snapshot" className="stack">
      <h2>Capture a new snapshot</h2>
      <label>
        Content type{" "}
        <select
          value={contentType}
          onChange={(event) => setContentType(event.target.value as SourceAdmitIn["snapshot"]["content_type"])}
        >
          {CONTENT_TYPES.map((type) => (
            <option key={type}>{type}</option>
          ))}
        </select>
      </label>
      <label>
        Captured content <textarea value={content} onChange={(event) => setContent(event.target.value)} rows={6} required />
      </label>
      <button type="submit" disabled={capture.isPending}>
        {capture.isPending ? "Capturing…" : "Capture snapshot"}
      </button>
      {capture.isError && <p className="error">{capture.error.message}</p>}
    </form>
  );
}
