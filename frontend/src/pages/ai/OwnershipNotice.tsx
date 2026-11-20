import { useState } from "react";
import { useAiCredentialOwnership, useOwnershipAction, type OwnershipAction } from "../../api/aiQueries";
import type { AiCredentialOwnership } from "../../api/client";
import { ConfirmDialog } from "./ConfirmDialog";

const DIALOGS: Record<OwnershipAction, { title: string; confirm: string; body: string[] }> = {
  confirm: {
    title: "Confirm this is the original installation?",
    confirm: "Yes, this is the original",
    body: [
      "Confirm only if this data folder is the installation you have been using, not a copy of it.",
      "Its saved API keys become usable here. If this folder is actually a copy, the original installation " +
        "would lose access to its keys until it is registered again.",
    ],
  },
  "register-independent": {
    title: "Register as an independent installation?",
    confirm: "Register independently",
    body: [
      "This installation gets its own credential storage. The API keys configured here are cleared and must be " +
        "added again on the provider cards.",
      "No credential is deleted: the keys of the other installation stay with it.",
    ],
  },
  transfer: {
    title: "Transfer credential ownership here?",
    confirm: "Transfer ownership",
    body: [
      "Use this only if you moved this installation's data folder. The keys saved for it become usable at this " +
        "location; the old location no longer has a database.",
    ],
  },
};

const ACTION_LABEL: Record<OwnershipAction, string> = {
  confirm: "This is the original installation…",
  "register-independent": "Register as an independent installation…",
  transfer: "Transfer ownership here…",
};

function availableActions(ownership: AiCredentialOwnership): OwnershipAction[] {
  const actions: OwnershipAction[] = [];
  if (ownership.can_transfer) actions.push("transfer");
  if (ownership.can_confirm) actions.push("confirm");
  if (ownership.can_register_independent) actions.push("register-independent");
  return actions;
}

/**
 * Explains why AI credentials are locked (a copied, moved or unregistered data folder) and offers the
 * explicit, confirmed ways to resolve it. Shows no namespace, registry location or folder path.
 */
export function OwnershipNotice() {
  const ownership = useAiCredentialOwnership();
  const action = useOwnershipAction();
  const [pending, setPending] = useState<OwnershipAction | null>(null);
  const [done, setDone] = useState<string | null>(null);

  if (ownership.isError) {
    return (
      <div className="card ownership" role="alert">
        <p className="error">Credential ownership could not be checked: {ownership.error.message}</p>
        <p className="muted">AI keys stay locked until it can be verified.</p>
      </div>
    );
  }
  if (!ownership.data) return null;
  const data = ownership.data;
  const actions = availableActions(data);
  const legacyOnly = data.status === "owned";
  if (legacyOnly && !data.legacy_claimable && !done) return null;

  const dialog = pending ? DIALOGS[pending] : null;
  return (
    <section className="card ownership" aria-labelledby="ownership-heading" role={legacyOnly ? undefined : "alert"}>
      <h2 id="ownership-heading">{legacyOnly ? "Keys from an older version" : "AI credentials are locked"}</h2>
      {done && <p className="success" role="status">{done}</p>}
      {legacyOnly ? (
        data.legacy_claimable && (
          <p>
            Keys saved by an older version of the studio can only be used by the original installation. If this
            data folder is the original, confirm it to use them; otherwise add the keys again.
          </p>
        )
      ) : (
        <>
          <p>{data.message}</p>
          <p className="muted">
            Until this is resolved, API keys cannot be saved, tested or removed here, and stored credentials cannot
            be cleaned up.
          </p>
        </>
      )}
      {actions.length > 0 && (
        <div className="actions">
          {actions.map((item) => (
            <button key={item} type="button" disabled={action.isPending}
                    className={item === "register-independent" ? undefined : "danger"}
                    onClick={() => setPending(item)}>
              {ACTION_LABEL[item]}
            </button>
          ))}
        </div>
      )}
      {action.error && <p className="error">Ownership was not changed: {action.error.message}</p>}
      {dialog && pending && (
        <ConfirmDialog
          title={dialog.title}
          confirmLabel={action.isPending ? "Working…" : dialog.confirm}
          cancelLabel="Cancel"
          busy={action.isPending}
          onCancel={() => setPending(null)}
          onConfirm={() =>
            action.mutate(pending, {
              onSuccess: (result) =>
                setDone(result.status === "owned"
                  ? pending === "register-independent"
                    ? "Registered. Add this installation's API keys again on the provider cards."
                    : "Ownership confirmed. This installation's AI credentials are unlocked."
                  : "Ownership was updated, but credentials are still locked."),
              onSettled: () => setPending(null),
            })
          }
        >
          {dialog.body.map((paragraph) => (
            <p key={paragraph}>{paragraph}</p>
          ))}
        </ConfirmDialog>
      )}
    </section>
  );
}
