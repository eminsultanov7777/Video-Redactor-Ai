import { useMemo, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { usePackage, usePackageVersion, usePackages, usePlan, usePlanVersion, usePlanVersions, usePlans, useSource, useSources, useAdmitSource, useAddSnapshot, useSourceStatusAction, useCreatePackage, useCreatePackageVersion, useCreatePlan, useCreatePlanVersion, usePackageVersions, useSnapshotContent, useSnapshotIntegrity, useSnapshots, useReviewPackageVersion, useReviewPlanVersion } from "../api/researchQueries";
import type { Claim, ClaimInput, PackageVersionInput, PlanVersionInput, SnapshotInput, SourceAdmissionInput, SourceCategory, SourceKind, RightsStatus } from "../api/research";
import type { Project } from "../api/client";

type Tab = "sources" | "packages" | "plans";
const categories: SourceCategory[] = ["official", "licensed", "user_provided", "secondary", "unknown"];
const rights: RightsStatus[] = ["unknown", "public_reference", "licensed", "user_owned", "restricted"];
const FILE_MIMES = ["application/pdf", "image/png", "image/jpeg"] as const;
type FileMime = typeof FILE_MIMES[number];
function isFileMime(value: string): value is FileMime { return (FILE_MIMES as readonly string[]).includes(value); }
const bytes = (n: number) => n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : `${(n / 1048576).toFixed(1)} MB`;
const shortHash = (s: string) => `${s.slice(0, 12)}…${s.slice(-8)}`;

function ErrorNote({ error }: { error: unknown }) {
  if (!error) return null;
  const message = error instanceof Error ? error.message : "Request failed";
  return <p className="error" role="alert">{message}</p>;
}

function IntegrityPill({ id }: { id: string }) {
  const [checked, setChecked] = useState(false);
  const query = useSnapshotIntegrity(id, checked);
  if (!checked) return <button type="button" className="integrity-check" onClick={() => setChecked(true)}>Verify hash</button>;
  if (query.isPending) return <span className="badge badge-neutral">Checking integrity…</span>;
  if (query.isError) return <span className="badge badge-warn">Integrity unavailable</span>;
  const text = query.data.status === "verified" ? "Hash verified" : query.data.status === "mismatch" ? "Hash mismatch" : "Snapshot missing";
  return <span className={`badge ${query.data.status === "verified" ? "badge-ok" : "badge-warn"}`}>{text}</span>;
}

function SnapshotContent({ id }: { id: string }) {
  const [open, setOpen] = useState(false);
  const content = useSnapshotContent(id, open);
  return <div className="snapshot-content-control">
    <button type="button" onClick={() => setOpen((v) => !v)}>{open ? "Hide captured content" : "View captured content"}</button>
    {open && (content.isPending ? <p className="muted">Verifying snapshot before display…</p> : content.isError ? <ErrorNote error={content.error} /> : content.data && <pre className="snapshot-text" aria-label="Captured source content">{content.data.encoding === "base64" ? "Binary snapshot stored and verified. Preview is unavailable for this file type." : content.data.content}</pre>)}
  </div>;
}

function AddSnapshotForm({ sourceId, projectId, onDone }: { sourceId: string; projectId: string; onDone: () => void }) {
  const add = useAddSnapshot(projectId, sourceId);
  const [kind, setKind] = useState<"text" | "file">("text");
  const [text, setText] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [note, setNote] = useState("");
  const [localError, setLocalError] = useState("");
  const [working, setWorking] = useState(false);
  async function submit(event: FormEvent) {
    event.preventDefault(); setLocalError(""); setWorking(true);
    try {
      let body: SnapshotInput;
      if (kind === "file") {
        if (!file || !isFileMime(file.type) || file.size > 10_000_000) throw new Error("Choose a PDF, PNG or JPEG no larger than 10 MB.");
        const dataUrl = await new Promise<string>((resolve, reject) => { const reader = new FileReader(); reader.onerror = () => reject(new Error("The selected file could not be read.")); reader.onload = () => resolve(String(reader.result)); reader.readAsDataURL(file); });
        body = { content_type: file.type, text: null, content_base64: dataUrl.split(",", 2)[1] ?? "", original_filename: file.name, retrieved_at: new Date().toISOString(), capture_note: note.trim() || null };
      } else {
        if (!text.trim() || new TextEncoder().encode(text).length > 1_000_000) throw new Error("Enter captured text no larger than 1 MB.");
        body = { content_type: "text/plain", text, content_base64: null, original_filename: null, retrieved_at: new Date().toISOString(), capture_note: note.trim() || null };
      }
      await add.mutateAsync({ ...body, idempotency_key: crypto.randomUUID() }); setText(""); setFile(null); setNote(""); onDone();
    } catch (error) { setLocalError(error instanceof Error ? error.message : "Snapshot could not be added."); }
    finally { setWorking(false); }
  }
  return <form className="snapshot-add-form" onSubmit={submit}><div className="project-form-grid"><label>New capture type<select value={kind} onChange={(e) => setKind(e.target.value as typeof kind)}><option value="text">Text</option><option value="file">PDF / image</option></select></label>{kind === "text" ? <label className="field-span">Captured text<textarea rows={3} value={text} onChange={(e) => setText(e.target.value)} /></label> : <label>Permitted file<input type="file" accept="application/pdf,image/png,image/jpeg" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></label>}<label>Capture note<input maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} /></label></div><ErrorNote error={localError || add.error}/><div className="actions"><button className="primary" disabled={working || !projectId}>{working ? "Saving snapshot…" : "Add immutable snapshot"}</button><button type="button" onClick={onDone} disabled={working}>Cancel</button></div></form>;
}

function SourceDetail({ id, canMutate }: { id: string; canMutate: boolean }) {
  const source = useSource(id);
  const snapshots = useSnapshots(id);
  const changeStatus = useSourceStatusAction(source.data?.project_id ?? "");
  const [confirming, setConfirming] = useState(false);
  const [adding, setAdding] = useState(false);
  return <section className="panel research-detail-panel">
    <div className="panel-header"><div><span className="panel-kicker">Source provenance</span><h3>{source.data?.title ?? "Source details"}</h3></div>{source.data && <button type="button" className={source.data.status === "active" ? "danger" : ""} onClick={() => setConfirming(true)} disabled={!canMutate}>{source.data.status === "active" ? "Archive source" : "Unarchive source"}</button>}</div>
    {source.isPending && <p className="muted">Loading source details…</p>}
    {source.isError && <ErrorNote error={source.error}/>}
    {source.data && <div className="source-provenance"><span className="badge badge-neutral">{source.data.kind}</span><span>{source.data.source_category.replaceAll("_", " ")}</span><span>Rights: {source.data.rights_status.replaceAll("_", " ")}</span>{source.data.publisher && <span>Publisher: {source.data.publisher}</span>}{source.data.author && <span>Author: {source.data.author}</span>}{source.data.published_on && <span>Published: {source.data.published_on}</span>}{source.data.url && <a href={source.data.url} target="_blank" rel="noreferrer">Reference URL ↗</a>}<span>Origin: {source.data.origin_policy}</span><span>Revision {source.data.version}</span></div>}
    {confirming && source.data && <div className="confirm-inline" role="group" aria-label="Confirm source status change"><span>{source.data.status === "active" ? "Archive this source? Existing snapshots remain available." : "Restore this source to active status?"}</span><button type="button" onClick={() => setConfirming(false)} disabled={changeStatus.isPending}>Cancel</button><button type="button" className="primary" disabled={changeStatus.isPending} onClick={() => changeStatus.mutate({ id, version: source.data!.version, action: source.data!.status === "active" ? "archive" : "unarchive" }, { onSuccess: () => { setConfirming(false); void source.refetch(); } })}>{changeStatus.isPending ? "Updating…" : "Confirm"}</button></div>}
    <ErrorNote error={changeStatus.error}/>
    <div className="panel-header snapshot-heading"><div><span className="panel-kicker">Snapshot history</span><h3>Immutable captures</h3></div><div className="actions"><button type="button" onClick={() => void snapshots.refetch()}>Refresh</button>{source.data?.status === "active" && canMutate && <button type="button" onClick={() => setAdding((v) => !v)}>{adding ? "Close capture" : "Add snapshot"}</button>}</div></div>
    {adding && source.data?.status === "active" && <AddSnapshotForm sourceId={id} projectId={source.data.project_id} onDone={() => { setAdding(false); void snapshots.refetch(); void source.refetch(); }} />}
    {snapshots.isPending && <p className="muted">Loading snapshot history…</p>}
    {snapshots.isError && <ErrorNote error={snapshots.error} />}
    {snapshots.data?.snapshots.length === 0 && <p className="muted">No snapshots are available for this source.</p>}
    {snapshots.data?.snapshots.map((snapshot) => <article className="snapshot-row" key={snapshot.id}>
      <div><strong>Version {snapshot.version}</strong><span className="muted">{snapshot.content_type} · {bytes(snapshot.size_bytes)} · {new Date(snapshot.captured_at).toLocaleString()}</span><code title={snapshot.sha256}>{shortHash(snapshot.sha256)}</code></div>
      <IntegrityPill id={snapshot.id} />
      <SnapshotContent id={snapshot.id} />
    </article>)}
  </section>;
}

function AdmissionForm({ project, onDone }: { project: Project; onDone: () => void }) {
  const admit = useAdmitSource(project.id);
  const [kind, setKind] = useState<SourceKind>("url");
  const [title, setTitle] = useState("");
  const [url, setUrl] = useState("");
  const [content, setContent] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [category, setCategory] = useState<SourceCategory>("unknown");
  const [rightsStatus, setRightsStatus] = useState<RightsStatus>("unknown");
  const [publisher, setPublisher] = useState("");
  const [author, setAuthor] = useState("");
  const [publishedOn, setPublishedOn] = useState("");
  const [termsNote, setTermsNote] = useState("");
  const [captureNote, setCaptureNote] = useState("");
  const [working, setWorking] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault(); setLocalError("");
    if (!title.trim() || (kind === "url" && !url.trim()) || ((kind === "text" || kind === "url") && !content.trim()) || (kind === "file" && !file)) return;
    setWorking(true);
    try {
      if (kind === "url") {
        if (!/^https?:\/\//.test(url.trim())) throw new Error("Use a lowercase http:// or https:// URL.");
        const parsed = new URL(url.trim());
        if (parsed.username || parsed.password) throw new Error("URLs containing user information are not accepted.");
      }
      let snapshot: SourceAdmissionInput["snapshot"];
      if (kind === "file" && file) {
        if (!file || !isFileMime(file.type) || file.size > 10_000_000) throw new Error("Choose a PDF, PNG or JPEG file no larger than 10 MB.");
        const dataUrl = await new Promise<string>((resolve, reject) => {
          const reader = new FileReader(); reader.onerror = () => reject(new Error("The selected file could not be read.")); reader.onload = () => resolve(String(reader.result)); reader.readAsDataURL(file);
        });
        snapshot = { content_type: file.type, text: null, content_base64: dataUrl.split(",", 2)[1] ?? "", original_filename: file.name, retrieved_at: new Date().toISOString(), capture_note: captureNote.trim() || null };
      } else {
        const contentType: SnapshotInput["content_type"] = kind === "url" ? "text/html" : "text/plain";
        if (content.includes("\0")) throw new Error("Captured text cannot contain a NUL character.");
        if (new TextEncoder().encode(content).length > 1_000_000) throw new Error("Captured text must be no larger than 1 MB.");
        snapshot = { content_type: contentType, text: content, content_base64: null, original_filename: null, retrieved_at: new Date().toISOString(), capture_note: captureNote.trim() || null };
      }
      const body: SourceAdmissionInput = {
        kind, title: title.trim(), url: kind === "url" ? url.trim() : null, source_category: category,
        rights_status: rightsStatus, terms_note: termsNote.trim() || null, publisher: publisher.trim() || null,
        author: author.trim() || null, published_on: publishedOn || null,
        idempotency_key: crypto.randomUUID(), snapshot,
      };
      await admit.mutateAsync(body);
      setTitle(""); setUrl(""); setContent(""); setFile(null); setCaptureNote(""); setPublisher(""); setAuthor(""); setPublishedOn(""); setTermsNote(""); onDone();
    } catch (error) {
      if (error instanceof Error && error.message) {
        // Local validation failures are surfaced through the same alert area as API failures.
        setLocalError(error.message);
      }
    } finally { setWorking(false); }
  }

  const [localError, setLocalError] = useState("");
  return <form className="panel admission-form" onSubmit={submit}>
    <div className="panel-header"><div><span className="panel-kicker">Source admission</span><h3>Capture a reference</h3></div><span className="badge badge-ok">Manual only</span></div>
    <p className="muted">A URL is provenance only. Paste a capture you are permitted to use; the studio never fetches or crawls the address.</p>
    <div className="project-form-grid">
      <label>Capture type<select value={kind} onChange={(e) => { setKind(e.target.value as SourceKind); setFile(null); }}><option value="url">URL + saved text</option><option value="text">Text note</option><option value="file">PDF / image</option></select></label>
      <label>Source category<select value={category} onChange={(e) => setCategory(e.target.value as SourceCategory)}>{categories.map((x) => <option key={x} value={x}>{x.replaceAll("_", " ")}</option>)}</select></label>
      <label>Rights status<select value={rightsStatus} onChange={(e) => setRightsStatus(e.target.value as RightsStatus)}>{rights.map((x) => <option key={x} value={x}>{x.replaceAll("_", " ")}</option>)}</select></label>
    </div>
    <label>Source title<input required maxLength={300} value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Describe this reference" /></label>
    {kind === "url" && <label>Reference URL<input required type="url" maxLength={2048} value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…" /></label>}
    <div className="project-form-grid"><label>Publisher<input maxLength={500} value={publisher} onChange={(e) => setPublisher(e.target.value)}/></label><label>Author<input maxLength={500} value={author} onChange={(e) => setAuthor(e.target.value)}/></label><label>Publication date<input type="date" value={publishedOn} onChange={(e) => setPublishedOn(e.target.value)}/></label><label>Terms / rights note<input maxLength={2000} value={termsNote} onChange={(e) => setTermsNote(e.target.value)} placeholder="Optional note about source terms"/></label></div>
    {kind === "file" ? <label>Permitted file<input required type="file" accept="application/pdf,image/png,image/jpeg" onChange={(e) => setFile(e.target.files?.[0] ?? null)} /><span className="field-hint">PDF, PNG or JPEG · maximum 10 MB. Filename is display metadata only.</span></label> : <label>{kind === "url" ? "Saved page text or HTML" : "Source text"}<textarea required rows={5} value={content} onChange={(e) => setContent(e.target.value)} maxLength={1_000_000} placeholder={kind === "url" ? "Paste the content you captured yourself. HTML is stored as text and never rendered." : "Paste or write source material you are permitted to use."} /></label>}
    <label>Capture note <span className="muted">(optional)</span><input maxLength={500} value={captureNote} onChange={(e) => setCaptureNote(e.target.value)} placeholder="How this capture was obtained" /></label>
    {(localError || admit.error) && <ErrorNote error={localError || admit.error} />}
    <div className="actions"><button className="primary" type="submit" disabled={working || !project || project.status === "archived"}>{working ? "Saving immutable snapshot…" : "Admit source and save snapshot"}</button><span className="field-hint">Stored content is immutable and hash-verified on every read.</span></div>
  </form>;
}

function SourcesTab({ project }: { project: Project }) {
  const [filter, setFilter] = useState<"active" | "archived" | "all">("active");
  const sources = useSources(project.id, filter);
  const [selected, setSelected] = useState<string | null>(null);
  return <div className="research-tab-grid">
    <AdmissionForm project={project} onDone={() => void sources.refetch()} />
    <section className="research-list-column">
      <div className="panel"><div className="panel-header"><div><span className="panel-kicker">Project library</span><h3>Admitted sources</h3></div><select aria-label="Filter sources" value={filter} onChange={(e) => { setFilter(e.target.value as typeof filter); setSelected(null); }}><option value="active">Active</option><option value="archived">Archived</option><option value="all">All sources</option></select></div>
        {sources.isPending && <p className="muted" role="status">Loading source library…</p>}
        {sources.isError && <div role="alert"><p className="error">Sources could not be loaded.</p><button onClick={() => void sources.refetch()}>Try again</button></div>}
        {sources.data?.sources.length === 0 && <div className="empty-state"><strong>No sources admitted</strong><p>Use the form to save a permitted text, URL capture or file.</p></div>}
        {sources.data?.sources.map((source) => <button type="button" className={`research-list-item ${selected === source.id ? "selected" : ""}`} key={source.id} onClick={() => setSelected(source.id)}>
          <span className="research-item-icon" aria-hidden="true">{source.kind === "url" ? "↗" : source.kind === "file" ? "▧" : "¶"}</span><span className="research-item-copy"><strong>{source.title}</strong><small>{source.source_category.replaceAll("_", " ")} · {source.rights_status.replaceAll("_", " ")}</small><small>{source.url ?? `${source.kind} capture`}</small></span><span className="badge badge-neutral">{source.status}</span>
        </button>)}
      </div>
      {selected && <SourceDetail key={selected} id={selected} canMutate={project.status === "active"} />}
    </section>
  </div>;
}

function ReviewBadge({ state }: { state: string }) {
  const tone = state === "approved" ? "badge-ok" : state === "stale" ? "badge-warn" : state === "rejected" ? "badge-bad" : "badge-pending";
  return <span className={`badge ${tone}`}>{state}</span>;
}

function PackageEditor({ project }: { project: Project }) {
  const packages = usePackages(project.id);
  const create = useCreatePackage(project.id);
  const [title, setTitle] = useState("");
  const [selected, setSelected] = useState("");
  const [selectedVersionId, setSelectedVersionId] = useState("");
  const versions = usePackageVersions(selected);
  const [topic, setTopic] = useState("");
  const [summary, setSummary] = useState("");
  const [statement, setStatement] = useState("");
  const [criticality, setCriticality] = useState<Claim["criticality"]>("medium");
  const [disposition, setDisposition] = useState<Claim["disposition"]>("unresolved");
  const [snapshotId, setSnapshotId] = useState("");
  const [relation, setRelation] = useState<"supports" | "contradicts" | "context">("supports");
  const [locatorType, setLocatorType] = useState<"text_quote" | "char_range" | "page" | "section">("text_quote");
  const [locator, setLocator] = useState("");
  const [claimDrafts, setClaimDrafts] = useState<ClaimInput[]>([]);
  const createVersion = useCreatePackageVersion(project.id, selected);
  const review = useReviewPackageVersion(project.id);
  const canCreatePackage = title.trim().length > 0;
  const currentClaimEvidence = snapshotId && locator.trim() ? [{ snapshot_id: snapshotId, relation, locator_type: locatorType, locator: locator.trim() }] : [];
  const claimIssue = statement.trim() && ((disposition === "supported" && (currentClaimEvidence.length === 0 || relation !== "supports")) || (disposition === "contradicted" && (currentClaimEvidence.length === 0 || relation !== "contradicts")))
    ? disposition === "supported" ? "Supported claims need a supports citation." : "Contradicted claims need a contradicts citation."
    : "";
  const makeCurrentClaim = (): ClaimInput => ({ statement: statement.trim(), criticality, disposition, evidence: currentClaimEvidence });

  const submitVersion = async (e: FormEvent) => {
    e.preventDefault(); if (!selected || !topic.trim()) return;
    if (claimIssue) return;
    const claims: ClaimInput[] = [...claimDrafts, ...(statement.trim() ? [makeCurrentClaim()] : [])];
    const body: PackageVersionInput = { topic: topic.trim(), ...(summary.trim() ? { summary: summary.trim() } : {}), claims };
    const saved = await createVersion.mutateAsync(body); setSelectedVersionId(saved.id); setStatement(""); setLocator(""); setClaimDrafts([]);
  };
  const latest = versions.data?.versions[0];
  const selectedPackage = packages.data?.packages.find((x) => x.id === selected);
  const packageDetail = usePackage(selected);
  const versionToShow = selectedVersionId || latest?.id || "";
  const latestDetail = usePackageVersion(versionToShow);
  const selectedSummary = versions.data?.versions.find((version) => version.id === versionToShow);
  const sources = useSources(project.id);
  const [evidenceSourceId, setEvidenceSourceId] = useState("");
  const evidenceSnapshots = useSnapshots(evidenceSourceId);
  const snapshotOptions = useMemo(() => {
    const source = sources.data?.sources.find((s) => s.id === evidenceSourceId);
    return evidenceSnapshots.data?.snapshots.map((s) => ({ id: s.id, label: `${source?.title ?? "Source"} · v${s.version}` })) ?? [];
  }, [evidenceSnapshots.data, evidenceSourceId, sources.data]);
  return <div className="research-tab-grid">
    <section className="panel"><div className="panel-header"><div><span className="panel-kicker">Evidence-led research</span><h3>Research packages</h3></div></div>
      <form className="inline-create" onSubmit={(e) => { e.preventDefault(); if (canCreatePackage) create.mutate(title, { onSuccess: (item) => { setSelected(item.id); setSelectedVersionId(""); setTitle(""); } }); }}><label htmlFor="new-package">New package</label><div className="inline-input"><input id="new-package" value={title} maxLength={300} onChange={(e) => setTitle(e.target.value)} placeholder="Package title" disabled={project.status === "archived"}/><button className="primary" disabled={!canCreatePackage || create.isPending || project.status === "archived"}>Create</button></div></form>
      <ErrorNote error={create.error} />
      {packages.isPending ? <p className="muted">Loading research packages…</p> : packages.isError ? <div role="alert"><p className="error">Research packages are unavailable.</p><button onClick={() => void packages.refetch()}>Try again</button></div> : packages.data.packages.length === 0 ? <div className="empty-state"><strong>No research packages yet</strong><p>Packages hold immutable, versioned claims and evidence.</p></div> : packages.data.packages.map((item) => <button key={item.id} type="button" className={`research-list-item ${selected === item.id ? "selected" : ""}`} onClick={() => { setSelected(item.id); setSelectedVersionId(""); }}><span className="research-item-icon" aria-hidden="true">▤</span><span className="research-item-copy"><strong>{item.title}</strong><small>{item.version_count} version{item.version_count === 1 ? "" : "s"}</small></span></button>)}
    </section>
    <section className="research-list-column">
      {!selectedPackage ? <div className="panel empty-state"><strong>Select a research package</strong><p>Version history, evidence and human review appear here.</p></div> : <>
        <section className="panel"><div className="panel-header"><div><span className="panel-kicker">{selectedPackage.title}</span><h3>Version history</h3></div>{selectedSummary && <ReviewBadge state={selectedSummary.review.state}/>}</div>
          {selectedSummary?.review.stale_reasons.map((reason) => <p key={reason} className="warning">Stale: {reason}</p>)}
          {selectedSummary && <div className="hash-row"><span>Content hash</span><code title={selectedSummary.content_sha256}>{shortHash(selectedSummary.content_sha256)}</code><span>· {selectedSummary.claim_count} claims · {selectedSummary.unresolved_critical_count} unresolved critical</span></div>}
          {packageDetail.data?.latest_version && <p className="muted">Current package revision: v{packageDetail.data.latest_version.version} · {packageDetail.data.latest_version.claim_count} claims · {packageDetail.data.latest_version.unresolved_critical_count} critical unresolved</p>}
          {versions.data?.versions.map((v) => <button type="button" className={`version-row version-select ${versionToShow === v.id ? "selected" : ""}`} key={v.id} onClick={() => setSelectedVersionId(v.id)}><span><strong>v{v.version} · {v.topic}</strong><small>{v.claim_count} claims · {new Date(v.created_at).toLocaleString()}</small></span><ReviewBadge state={v.review.state}/></button>)}
          {latestDetail.data?.claims.map((claim) => <article className={`claim-card ${claim.criticality === "critical" && claim.disposition === "unresolved" ? "claim-critical" : ""}`} key={claim.id}><div className="panel-header"><strong>{claim.statement}</strong><span className="badge badge-neutral">{claim.criticality} · {claim.disposition}</span></div>{claim.criticality === "critical" && claim.disposition === "unresolved" && <p className="critical-note">Unresolved critical claim · blocks approval</p>}{claim.evidence.map((evidence) => <div className="evidence-row" key={evidence.id}><span>{evidence.relation} · {evidence.locator_type}</span><code title={evidence.snapshot_sha256}>{shortHash(evidence.snapshot_sha256)}</code><span>{evidence.locator}</span>{!evidence.snapshot_is_latest && <ReviewBadge state="stale"/>}</div>)}</article>)}
          {latestDetail.data?.approvals.length ? <div className="approval-history"><h4>Human review history</h4>{latestDetail.data.approvals.map((decision) => <div key={decision.id} className="approval-row"><ReviewBadge state={decision.decision}/><span>{decision.reviewer} · {new Date(decision.decided_at).toLocaleString()}</span><code title={decision.target_sha256}>{shortHash(decision.target_sha256)}</code>{decision.note && <p>{decision.note}</p>}</div>)}</div> : null}
          {selectedSummary && <div className="actions"><button type="button" disabled={project.status === "archived" || !selectedSummary.review.is_latest || selectedSummary.review.state === "approved" || selectedSummary.review.state === "stale" || selectedSummary.unresolved_critical_count > 0 || review.isPending} onClick={() => review.mutate({ versionId: selectedSummary.id, decision: "approve", sha: selectedSummary.content_sha256, note: null })}>Approve this exact version</button><button type="button" disabled={project.status === "archived" || review.isPending} onClick={() => review.mutate({ versionId: selectedSummary.id, decision: "reject", sha: selectedSummary.content_sha256, note: null })}>Reject</button></div>}
          {selectedSummary?.unresolved_critical_count ? <p className="critical-note" role="alert">Approval blocked: {selectedSummary.unresolved_critical_count} critical claim{selectedSummary.unresolved_critical_count === 1 ? " is" : "s are"} unresolved.</p> : null}
          {selectedSummary?.review.stale_reasons.length ? <p className="warning" role="alert">This version is stale and cannot be approved. Create a new version against current snapshots.</p> : null}<ErrorNote error={review.error}/>
        </section>
        <form className="panel version-editor" onSubmit={submitVersion}><div className="panel-header"><div><span className="panel-kicker">Append-only</span><h3>Create a new package version</h3></div><span className="section-caption">Existing versions are never edited</span></div>
          <label>Topic<input required maxLength={1000} value={topic} onChange={(e) => setTopic(e.target.value)} /></label><label>Summary <textarea rows={3} maxLength={20000} value={summary} onChange={(e) => setSummary(e.target.value)} /></label>
          {claimDrafts.map((claim, index) => <div className="claim-draft-row" key={`${claim.statement}-${index}`}><span><strong>{index + 1}. {claim.statement}</strong><small>{claim.criticality} · {claim.disposition} · {claim.evidence?.length ?? 0} evidence item(s)</small></span><button type="button" aria-label={`Remove claim ${index + 1}`} onClick={() => setClaimDrafts((items) => items.filter((_, i) => i !== index))}>Remove</button></div>)}
          <details><summary>Add a claim and evidence</summary><div className="project-form-grid"><label>Claim statement<input maxLength={1000} value={statement} onChange={(e) => setStatement(e.target.value)} disabled={project.status === "archived"}/></label><label>Criticality<select value={criticality} onChange={(e) => setCriticality(e.target.value as Claim["criticality"])} disabled={project.status === "archived"}>{["low","medium","high","critical"].map((x) => <option key={x}>{x}</option>)}</select></label><label>Disposition<select value={disposition} onChange={(e) => setDisposition(e.target.value as Claim["disposition"])} disabled={project.status === "archived"}>{["unresolved","supported","contradicted","opinion"].map((x) => <option key={x}>{x}</option>)}</select></label><label>Evidence source<select value={evidenceSourceId} onChange={(e) => { setEvidenceSourceId(e.target.value); setSnapshotId(""); }} disabled={project.status === "archived"}><option value="">Choose source</option>{sources.data?.sources.map((s) => <option key={s.id} value={s.id}>{s.title}</option>)}</select></label><label>Evidence snapshot<select value={snapshotId} onChange={(e) => setSnapshotId(e.target.value)} disabled={project.status === "archived"}><option value="">No evidence</option>{snapshotOptions.map((x) => <option key={x.id} value={x.id}>{x.label}</option>)}</select></label><label>Evidence relation<select value={relation} onChange={(e) => setRelation(e.target.value as typeof relation)} disabled={project.status === "archived"}>{["supports","contradicts","context"].map((x) => <option key={x}>{x}</option>)}</select></label><label>Locator type<select value={locatorType} onChange={(e) => setLocatorType(e.target.value as typeof locatorType)} disabled={project.status === "archived"}>{["text_quote","char_range","page","section"].map((x) => <option key={x}>{x}</option>)}</select></label><label className="field-span">Locator<input value={locator} maxLength={2000} onChange={(e) => setLocator(e.target.value)} placeholder="Exact quote, start:end, page number or section" disabled={project.status === "archived"}/></label></div><ErrorNote error={claimIssue}/><button type="button" disabled={project.status === "archived" || !statement.trim() || Boolean(claimIssue) || claimDrafts.length >= 200} onClick={() => { setClaimDrafts((items) => [...items, makeCurrentClaim()]); setStatement(""); setSnapshotId(""); setLocator(""); }}>{claimDrafts.length > 0 ? "Add another claim" : "Add claim to version"}</button></details>
          <ErrorNote error={createVersion.error}/><button className="primary" type="submit" disabled={project.status === "archived" || !topic.trim() || Boolean(claimIssue) || claimDrafts.length > 200 || createVersion.isPending}>{createVersion.isPending ? "Saving version…" : "Save new version"}</button>
        </form>
      </>}
    </section>
  </div>;
}

function PlanEditor({ project }: { project: Project }) {
  const plans = usePlans(project.id);
  const packages = usePackages(project.id);
  const create = useCreatePlan(project.id);
  const [title, setTitle] = useState("");
  const [planId, setPlanId] = useState("");
  const selectedPlan = plans.data?.plans.find((x) => x.id === planId);
  const planDetail = usePlan(planId);
  const planVersions = usePlanVersions(planId);
  const [selectedPlanVersionId, setSelectedPlanVersionId] = useState("");
  const currentPlanVersionId = selectedPlanVersionId || planVersions.data?.versions[0]?.id || "";
  const planVersion = usePlanVersion(currentPlanVersionId).data;
  const [packageId, setPackageId] = useState("");
  const versions = usePackageVersions(packageId);
  const eligible = (versions.data?.versions ?? []).filter((v) => v.review.state === "approved" && v.review.is_latest && v.unresolved_critical_count === 0);
  const [packageVersionId, setPackageVersionId] = useState("");
  const [format, setFormat] = useState<"short" | "long_form">(project.default_format ?? "long_form");
  const [angle, setAngle] = useState(""); const [hook, setHook] = useState(""); const [promise, setPromise] = useState(""); const [outline, setOutline] = useState("");
  const createVersion = useCreatePlanVersion(project.id, planId);
  const review = useReviewPlanVersion(project.id);
  const submitVersion = async (e: FormEvent) => { e.preventDefault(); if (!packageVersionId) return; const body: PlanVersionInput = { research_package_version_id: packageVersionId, format, angle: angle.trim(), hook: hook.trim() || null, audience_promise: promise.trim() || null, outline: outline.trim() }; const saved = await createVersion.mutateAsync(body); setSelectedPlanVersionId(saved.id); };
  return <div className="research-tab-grid">
    <section className="panel"><div className="panel-header"><div><span className="panel-kicker">Production planning</span><h3>Content plans</h3></div></div><form className="inline-create" onSubmit={(e) => { e.preventDefault(); if (title.trim()) create.mutate(title.trim(), { onSuccess: (p) => { setPlanId(p.id); setSelectedPlanVersionId(""); setTitle(""); } }); }}><label htmlFor="new-plan">New plan</label><div className="inline-input"><input id="new-plan" maxLength={300} value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Plan title" disabled={project.status === "archived"}/><button className="primary" disabled={!title.trim() || create.isPending || project.status === "archived"}>Create</button></div></form><ErrorNote error={create.error}/>
      {plans.isPending ? <p className="muted">Loading content plans…</p> : plans.isError ? <div role="alert"><p className="error">Plans are unavailable.</p><button onClick={() => void plans.refetch()}>Try again</button></div> : plans.data.plans.length === 0 ? <div className="empty-state"><strong>No content plans</strong><p>A plan version requires an effectively approved research package version.</p></div> : plans.data.plans.map((plan) => <button key={plan.id} type="button" className={`research-list-item ${planId === plan.id ? "selected" : ""}`} onClick={() => { setPlanId(plan.id); setSelectedPlanVersionId(""); }}><span className="research-item-icon">▦</span><span className="research-item-copy"><strong>{plan.title}</strong><small>{plan.version_count} version{plan.version_count === 1 ? "" : "s"}</small></span></button>)}
    </section>
    <section className="research-list-column">
      {selectedPlan && planDetail.isPending && <p className="muted">Loading plan details…</p>}
      {planVersions.data?.versions.map((version) => <button type="button" className={`version-row version-select ${version.id === currentPlanVersionId ? "selected" : ""}`} key={version.id} onClick={() => setSelectedPlanVersionId(version.id)}><span><strong>v{version.version} · {version.angle}</strong><small>{new Date(version.created_at).toLocaleString()}</small></span><ReviewBadge state={version.review.state}/></button>)}
      {selectedPlan && planVersion ? <article className="panel"><div className="panel-header"><div><span className="panel-kicker">{selectedPlan.title} · v{planVersion.version}</span><h3>{planVersion.angle}</h3></div><ReviewBadge state={planVersion.review.state}/></div><p><strong>Hook:</strong> {planVersion.hook || "Not set"}</p><p><strong>Audience promise:</strong> {planVersion.audience_promise || "Not set"}</p><pre className="plan-outline">{planVersion.outline}</pre>{planVersion.review.stale_reasons.map((x) => <p className="warning" key={x}>Stale: {x}</p>)}{planVersion.approvals.length > 0 && <div className="approval-history"><h4>Human review history</h4>{planVersion.approvals.map((decision) => <div key={decision.id} className="approval-row"><ReviewBadge state={decision.decision}/><span>{decision.reviewer} · {new Date(decision.decided_at).toLocaleString()}</span><code title={decision.target_sha256}>{shortHash(decision.target_sha256)}</code>{decision.note && <p>{decision.note}</p>}</div>)}</div>}<div className="actions"><button disabled={project.status === "archived" || !planVersion.review.is_latest || planVersion.review.state === "stale" || planVersion.review.state === "approved" || review.isPending} onClick={() => review.mutate({ versionId: planVersion.id, decision: "approve", sha: planVersion.content_sha256, note: null })}>Approve exact version</button><button disabled={project.status === "archived" || review.isPending} onClick={() => review.mutate({ versionId: planVersion.id, decision: "reject", sha: planVersion.content_sha256, note: null })}>Reject</button></div><ErrorNote error={review.error}/></article> : !selectedPlan && <div className="panel empty-state"><strong>Select or create a plan</strong><p>Drafts and review decisions will be shown here.</p></div>}
      {selectedPlan && <form className="panel version-editor" onSubmit={submitVersion}><div className="panel-header"><div><span className="panel-kicker">Human-reviewed input</span><h3>Draft a plan version</h3></div></div><label>Approved research package<select value={packageId} onChange={(e) => { setPackageId(e.target.value); setPackageVersionId(""); }} disabled={project.status === "archived"}><option value="">Choose package</option>{packages.data?.packages.map((p) => <option key={p.id} value={p.id}>{p.title}</option>)}</select></label><label>Approved package version<select required value={packageVersionId} onChange={(e) => setPackageVersionId(e.target.value)} disabled={project.status === "archived"}><option value="">Choose approved version</option>{eligible.map((v) => <option key={v.id} value={v.id}>v{v.version} · {v.topic}</option>)}</select></label>{packageId && !versions.isPending && eligible.length === 0 && <p className="warning">No current approved package version is eligible. Approve a current package version with no unresolved critical claims first.</p>}<div className="project-form-grid"><label>Format<select value={format} onChange={(e) => setFormat(e.target.value as typeof format)} disabled={project.status === "archived"}><option value="short">Short</option><option value="long_form">Long-form</option></select></label><label>Angle<input required maxLength={500} value={angle} onChange={(e) => setAngle(e.target.value)} disabled={project.status === "archived"}/></label><label>Hook<input maxLength={500} value={hook} onChange={(e) => setHook(e.target.value)} disabled={project.status === "archived"}/></label><label>Audience promise<input maxLength={500} value={promise} onChange={(e) => setPromise(e.target.value)} disabled={project.status === "archived"}/></label></div><label>Outline<textarea required rows={7} maxLength={20000} value={outline} onChange={(e) => setOutline(e.target.value)} disabled={project.status === "archived"}/></label><ErrorNote error={createVersion.error}/><button className="primary" disabled={project.status === "archived" || !packageVersionId || !angle.trim() || !outline.trim() || createVersion.isPending}>Create plan version</button></form>}
    </section>
  </div>;
}

export function ResearchHub({ project }: { project: Project }) {
  const [tab, setTab] = useState<Tab>("sources");
  const tabs: Array<{ id: Tab; label: string }> = [{ id: "sources", label: "Sources & snapshots" }, { id: "packages", label: "Research packages" }, { id: "plans", label: "Content plans" }];
  return <section className="research-hub">
    <div className="research-hub-heading"><div><p className="eyebrow">Research Hub</p><h2>Evidence workspace</h2><p className="page-subtitle">Manual source capture, immutable evidence and version-bound human review. No model calls or URL fetching.</p></div><Link to="/scripts" className="button planned-link">Script Studio <span className="badge badge-neutral">M3.1 planned</span></Link></div>
    <div className="research-tabs" role="group" aria-label="Research workspace sections">{tabs.map((item) => <button key={item.id} type="button" aria-pressed={tab === item.id} className={tab === item.id ? "selected" : ""} onClick={() => setTab(item.id)}>{item.label}</button>)}</div>
    {project.status === "archived" && <p className="warning" role="status">This project is archived. It is read-only; no new sources, versions or review decisions can be created.</p>}
    {tab === "sources" ? <SourcesTab project={project}/> : tab === "packages" ? <PackageEditor project={project}/> : <PlanEditor project={project}/>}
  </section>;
}
