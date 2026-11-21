import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
  useAiDefaultModel,
  useAiModels,
  useAiProviders,
  useSetDefaultModel,
  useStartModelCheck,
} from "../../api/aiQueries";
import type { AiModel, AiProvider, JobDetail } from "../../api/client";
import { formatTime } from "../JobsTable";
import { formatLimit } from "./format";
import { JobProgress, resultOf } from "./JobProgress";

const AVAILABILITY: Record<AiModel["availability"], { label: string; tone: string }> = {
  available: { label: "Listed by provider metadata", tone: "ok" },
  unavailable: { label: "Not available for text generation", tone: "bad" },
  unknown: { label: "Availability unknown", tone: "warn" },
};

/** Why an availability check cannot be started for this model, or null when it can. */
export function checkBlocker(model: AiModel, provider: AiProvider | undefined): string | null {
  if (!provider || !provider.enabled) return "Enable the provider first.";
  if (!provider.key_configured) return "Add an API key first.";
  if (!model.registered) return "Not registered yet: enable the provider.";
  if (!model.enabled) return "This model is disabled.";
  return null;
}

/** Explains a finished ``ai.model_check`` job. Metadata never proves generation access. */
export function modelCheckOutcome(job: JobDetail) {
  if (job.status === "cancelled") {
    return <p>Cancelled. The availability shown is the last recorded result.</p>;
  }
  if (job.status !== "succeeded") {
    return <p>Inconclusive: the model&apos;s availability was left unchanged.</p>;
  }
  const result = resultOf(job);
  let text = "The check finished without a usable answer.";
  if (result?.availability === "available") {
    text =
      "The provider's model metadata lists this model for text generation. This does not confirm that this key " +
      "may generate with it, or its quota or tier.";
  } else if (result?.reason === "not_found") {
    text = "The provider reported this model as not found.";
  } else if (result?.reason === "no_text_generation") {
    text = "The model exists, but its metadata does not offer text generation.";
  }
  return (
    <>
      <p>{text}</p>
      {result?.recorded !== true && (
        <p className="warning">The API key changed during the check, so this result was not saved.</p>
      )}
    </>
  );
}

function ModelCheck({ model, provider }: { model: AiModel; provider: AiProvider | undefined }) {
  const client = useQueryClient();
  const start = useStartModelCheck();
  const [jobId, setJobId] = useState<string | null>(null);
  const providerName = provider?.display_name ?? model.provider_id;

  if (!model.check_supported) {
    return (
      <div className="muted">
        Cannot be verified yet: whether {providerName} can serve this model under the enforced privacy settings
        cannot be checked without generating text.
      </div>
    );
  }
  const blocker = checkBlocker(model, provider);
  const blockerId = `check-blocker-${model.id}`;
  return (
    <div className="model-check">
      <button
        type="button"
        aria-label={`${jobId ? "Check again" : "Check availability"}: ${model.display_name}`}
        aria-describedby={blocker ? blockerId : undefined}
        disabled={blocker !== null || start.isPending}
        onClick={() => start.mutate(model.id, { onSuccess: (created) => setJobId(created.job_id) })}
      >
        {start.isPending ? "Starting…" : jobId ? "Check again" : "Check availability"}
      </button>
      {blocker && (
        <div id={blockerId} className="muted">
          {blocker}
        </div>
      )}
      {start.error && <div className="error">The check could not start: {start.error.message}</div>}
      {jobId && (
        <JobProgress
          key={jobId}
          jobId={jobId}
          noun="check"
          onFinished={() => void client.invalidateQueries({ queryKey: ["ai"] })}
          outcome={modelCheckOutcome}
        />
      )}
    </div>
  );
}

/** Why the backend would refuse this model as the default, or null when it can be selected. */
export function defaultBlocker(model: AiModel, provider: AiProvider | undefined): string | null {
  if (model.is_default) return "Current default.";
  if (!provider || !provider.enabled) return "Enable the provider to select this model.";
  if (!model.registered) return "Not registered yet: enable the provider.";
  if (!model.enabled) return "This model is disabled.";
  return null;
}

function DefaultModelCard({ models }: { models: AiModel[] }) {
  const current = useAiDefaultModel();
  if (current.isError) return <p className="error">The default model is unavailable: {current.error.message}</p>;
  if (!current.data) return <p className="muted">Loading the default model…</p>;
  const data = current.data;
  const model = models.find((item) => item.id === data.model_id);
  return (
    <article className="card" aria-label="Default model">
      <h2>Default model</h2>
      {data.model_id === null ? (
        <p className="muted">No default model is selected.</p>
      ) : (
        <>
          <p>
            <strong>{model?.display_name ?? data.model_id}</strong> <code className="muted">{data.model_id}</code>
            {data.provider_id && <span className="muted"> · {data.provider_id}</span>}
          </p>
          <p className="muted">Selected {formatTime(data.updated_at)}</p>
          {data.usable ? (
            <p>
              <span className="badge badge-ok">Metadata confirmed</span>{" "}
              <span className="muted">
                The provider lists this model for text generation. Whether this key may generate, and its quota or
                tier, is only known when a request is made.
              </span>
            </p>
          ) : (
            <p className="warning">
              Not usable for generation yet: the provider or model is disabled, or the model&apos;s availability has
              not been confirmed. A connection test checks the key only; use &quot;Check availability&quot; on the
              model below.
            </p>
          )}
        </>
      )}
    </article>
  );
}

export function ModelsPage() {
  const models = useAiModels();
  const providers = useAiProviders();
  const select = useSetDefaultModel();

  if (models.isError) return <p className="error">Models are unavailable: {models.error.message}</p>;
  if (!models.data || !providers.data) return <p className="muted">Loading models…</p>;
  const byId = new Map(providers.data.map((provider) => [provider.id, provider]));

  return (
    <div className="ai-page">
      <DefaultModelCard models={models.data} />
      <div className="section-heading"><h2>Curated models</h2><span className="section-caption">Maintained catalog · no automatic refresh</span></div>
      <p className="muted ai-explanation">
        A maintained list of verified models. Models are registered with unknown availability when their provider
        is enabled. &quot;Check availability&quot; asks the provider&apos;s model metadata once, without generating
        text, and never runs on its own. &quot;Listed by provider metadata&quot; means the metadata lists the model
        for text generation; it does not confirm generation access, quota or free-tier eligibility. &quot;Not
        available for text generation&quot; means the last check found the model missing or without text
        generation; the check&apos;s result says which. OpenRouter models cannot be verified yet and stay
        &quot;Availability unknown&quot;. Prices are not included.
      </p>
      {select.error && <p className="error">The default could not be changed: {select.error.message}</p>}
      {models.data.length === 0 ? (
        <p className="muted">No models are listed.</p>
      ) : (
        <div className="table-scroll">
          <table className="facts models">
            <thead>
              <tr>
                <th>Model</th>
                <th>Provider</th>
                <th>Availability</th>
                <th>Context</th>
                <th>Max output</th>
                <th>Tier</th>
                <th>Price</th>
                <th>Default</th>
              </tr>
            </thead>
            <tbody>
              {models.data.map((model) => {
                const blocker = defaultBlocker(model, byId.get(model.provider_id));
                const availability = AVAILABILITY[model.availability];
                return (
                  <tr key={model.id}>
                    <td>
                      {model.display_name}
                      <br />
                      <code className="muted">{model.id}</code>
                      {!model.registered && <div className="muted">not registered</div>}
                      {model.registered && !model.enabled && <div className="muted">disabled</div>}
                    </td>
                    <td>{byId.get(model.provider_id)?.display_name ?? model.provider_id}</td>
                    <td>
                      <span className={`badge badge-${availability.tone}`}>{availability.label}</span>
                      {model.last_validated_at && (
                        <div className="muted">Checked {formatTime(model.last_validated_at)}</div>
                      )}
                      <ModelCheck model={model} provider={byId.get(model.provider_id)} />
                    </td>
                    <td>{formatLimit(model.context_window_tokens)}</td>
                    <td>{formatLimit(model.max_output_tokens)}</td>
                    <td>{model.pricing_tier ?? "—"}</td>
                    <td>{model.price_configured ? "configured" : "not configured"}</td>
                    <td>
                      {model.is_default ? (
                        <span className="badge badge-ok">Default</span>
                      ) : (
                        <button
                          type="button"
                          disabled={blocker !== null || select.isPending}
                          aria-describedby={blocker ? `blocker-${model.id}` : undefined}
                          onClick={() => select.mutate(model.id)}
                        >
                          Set as default
                        </button>
                      )}
                      {blocker && !model.is_default && (
                        <div id={`blocker-${model.id}`} className="muted">
                          {blocker}
                        </div>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <p className="muted">
        &quot;Free&quot; and &quot;paid&quot; are informational, as listed by the provider when the catalog was
        verified; free availability can change.
      </p>
    </div>
  );
}
