import { SettingsForm } from "../../components/SettingsForm";
import { PageHeader } from "../../components/ui";

export default function ChannelsPage() {
  return (
    <div className="stack">
      <PageHeader title="Channels" lead="Chat apps people use to talk to Cerebrus." />
      <SettingsForm group="telegram" title="Telegram" />
    </div>
  );
}
