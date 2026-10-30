import { useWorkspaceContext } from "@/app/context";
import { SettingsDialog } from "./SettingsDialog";

/** `/settings` 深链：与弹窗共用同一套设置内容，只是以整页形式展示。 */
export default function SettingsPage() {
  const { workspace } = useWorkspaceContext();
  return <SettingsDialog workspace={workspace} standalone />;
}
