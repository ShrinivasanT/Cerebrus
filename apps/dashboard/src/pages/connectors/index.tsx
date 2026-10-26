import { useSearchParams } from "react-router";

import { SettingsForm } from "../../components/SettingsForm";
import { Icon } from "../../components/Icon";
import { PageHeader } from "../../components/ui";
import { ProvidersCard } from "./Providers";
import { Sources } from "./Sources";

export default function ConnectorsPage() {
  const [params] = useSearchParams();
  const connected = params.get("connected");
  return (
    <div className="stack loose">
      <PageHeader
        eyebrow="System"
        title="Connectors"
        lead="Where the company brain gets its knowledge, and which accounts people can connect."
      />
      {connected ? (
        <div className="notice ok" role="status">
          <Icon name="check" size={16} />
          <span>The shared {connected === "github" ? "GitHub" : connected} account is connected.</span>
        </div>
      ) : null}
      <ProvidersCard />
      <SettingsForm group="drive" title="Google Drive" />
      <Sources />
    </div>
  );
}
