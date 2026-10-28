import { useOutletContext } from "react-router-dom";

import type { Workspace } from "@/lib/types";

export interface WorkspaceOutletContext {
  workspace?: Workspace;
}

export function useWorkspaceContext(): WorkspaceOutletContext {
  return useOutletContext<WorkspaceOutletContext>();
}
