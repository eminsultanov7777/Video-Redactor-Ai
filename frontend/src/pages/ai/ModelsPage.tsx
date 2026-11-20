import { useAiDefaultModel, useAiModels, useAiProviders, useSetDefaultModel } from "../../api/aiQueries";
import type { AiModel, AiProvider } from "../../api/client";
import { formatTime } from "../JobsTable";
import { formatLimit } from "./format";

const AVAILABILITY: Record<AiModel["availability"], { label: string; tone: string }> = {
  available: { label: "Listed by provider metadata", tone: "ok" },
  unavailable: { label: "Not available for text generation", tone: "bad" },
  unknown: { label: "Availability unknown", tone: "warn" },
};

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
              Not usable for generation yet: the provider or model is disabled, or the model's availability has not
              been confirmed. A connection test checks the key only, and confirming model availability is not
              supported yet.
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
    <div>
      <DefaultModelCard models={models.data} />
      <h2>Curated models</h2>
      <p className="muted">
        A maintained list of verified models. Models are registered with unknown availability when their provider
        is enabled. "Listed by provider metadata" means the provider's model metadata lists the model for text
        generation; it does not confirm generation access, quota or free-tier eligibility. "Not available for text
        generation" means the last check found the model missing or without text generation; the check's job shows
        which. Prices are not included.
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
        "Free" and "paid" are informational, as listed by the provider when the catalog was verified; free
        availability can change.
      </p>
    </div>
  );
}
