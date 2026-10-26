import { useSearchParams } from "react-router";

import { Icon } from "../../components/Icon";
import { PageHeader } from "../../components/ui";
import { ChannelsCard, ProvidersCard } from "./cards";

const LABELS: Record<string, string> = {
  google_drive: "Google Drive",
  gmail: "Gmail",
  googlecalendar: "Google Calendar",
};

export default function ConnectionsPage() {
  const [params] = useSearchParams();
  const connected = params.get("connected");
  const failed = params.get("error");
  return (
    <div className="stack loose">
      <PageHeader
        eyebrow="Workspace"
        title="Connections"
        lead="Link a chat app to talk to the company brain, and connect your own accounts so answers can use your files, mail and calendar."
      />
      {connected ? (
        <div className="notice ok" role="status">
          <Icon name="check" size={16} />
          <span>{LABELS[connected] ?? connected} is connected. It can take a minute before new files show up in answers.</span>
        </div>
      ) : null}
      {failed ? (
        <div className="notice warn" role="alert">
          <Icon name="alert" size={16} />
          <span>{LABELS[failed] ?? failed} was not connected. Please try again.</span>
        </div>
      ) : null}
      <ChannelsCard />
      <ProvidersCard />
      <div className="notice info">
        <Icon name="info" size={16} />
        <span>
          GitHub uses one shared company account that your admin connects. What you may do with it is set by your
          admin's tool policies; anything that changes something always asks for your approval first.
        </span>
      </div>
    </div>
  );
}
