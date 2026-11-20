import { useDiagnostics } from "../api/queries";
import { StatusBadge } from "./StatusBadge";

const formatBytes = (value: number) => `${(value / 1024 ** 3).toFixed(1)} GB`;
const MISSING_TOOL = "not found on PATH (needed from M4)";

export function SettingsPage() {
  const { data, isError, refetch, isFetching } = useDiagnostics();
  return (
    <section>
      <h1>Settings &amp; Integrations</h1>
      <h2>Diagnostics</h2>
      <button type="button" onClick={() => void refetch()} disabled={isFetching}>
        {isFetching ? "Checking…" : "Run checks again"}
      </button>
      {isError && <p className="error">Diagnostics are unavailable.</p>}
      {data && (
        <table className="facts">
          <tbody>
            <tr>
              <th>Version</th>
              <td>{data.version}</td>
            </tr>
            <tr>
              <th>Data folder</th>
              <td>
                <code>{data.disk.data_root}</code> · {formatBytes(data.disk.free_bytes)} free
              </td>
            </tr>
            <tr>
              <th>Data folder access</th>
              <td>
                {Object.keys(data.disk.access_warnings).length === 0 ? (
                  <StatusBadge ok label="private (only your account, SYSTEM and Administrators)" />
                ) : (
                  <StatusBadge
                    ok={false}
                    label={`readable by others: ${Object.entries(data.disk.access_warnings)
                      .map(([folder, groups]) => `${folder} (${groups.join(", ")})`)
                      .join("; ")}`}
                  />
                )}
              </td>
            </tr>
            <tr>
              <th>Database</th>
              <td>
                <StatusBadge
                  ok={data.database.ok}
                  label={
                    data.database.ok
                      ? `schema ${data.database.revision}`
                      : `needs attention (${data.database.revision ?? "none"}, head ${data.database.head})`
                  }
                />
              </td>
            </tr>
            <tr>
              <th>FFmpeg</th>
              <td>
                <StatusBadge ok={Boolean(data.tools.ffmpeg)} label={data.tools.ffmpeg ?? MISSING_TOOL} />
              </td>
            </tr>
            <tr>
              <th>FFprobe</th>
              <td>
                <StatusBadge ok={Boolean(data.tools.ffprobe)} label={data.tools.ffprobe ?? MISSING_TOOL} />
              </td>
            </tr>
            <tr>
              <th>Worker</th>
              <td>
                <StatusBadge ok={data.worker.online} label={data.worker.online ? "online" : "offline"} />
              </td>
            </tr>
          </tbody>
        </table>
      )}
    </section>
  );
}
