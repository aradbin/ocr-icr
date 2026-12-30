import { useMutation, useQueryClient } from "@tanstack/react-query";
import { DownloadIcon, FileBracesIcon, FileSpreadsheetIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import type { Schemas } from "../api/client";
import { useApi } from "../api/context";
import { Notice } from "../app/parts";
import { messageId } from "../i18n/messages";
import { Text } from "../i18n/Text";
import { blobOf } from "./pageImage";
import { codeOf } from "./query";

const REAUTH_URL = "/api/v1/auth/login?reauth=true";
const FORMATS = [
  ["csv", FileSpreadsheetIcon],
  ["json", FileBracesIcon],
] as const;

/** Hands a file to the browser's own download, and forgets it. */
function save(file: Blob, name: string): void {
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  // The browser reads the file after the click: let go of it a little later.
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}

/** One finished form as a file, for supervisors who signed in recently (ADR 0049). The server
 * records who and when before it sends anything. */
export function Download({ doc, className }: { doc: Schemas["DocumentOut"]; className?: string }) {
  const api = useApi();
  const queries = useQueryClient();
  const download = useMutation({
    mutationFn: async (format: "csv" | "json") => {
      const file = blobOf(
        await api.POST("/api/v1/supervision/documents/{document_id}/download", {
          params: { path: { document_id: doc.id } },
          body: { format },
          parseAs: "blob",
        }),
      );
      save(file, `form-${doc.number}.${format}`);
    },
    onSuccess: () =>
      queries.invalidateQueries({ queryKey: ["supervision", "document", doc.id, "history"] }),
  });
  const failed = download.isError ? codeOf(download.error) : null;
  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger
          render={<Button size="sm" className={className} disabled={download.isPending} />}
        >
          <DownloadIcon data-icon="inline-start" />
          <Text id="document.download" />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-64">
          <DropdownMenuGroup>
            {FORMATS.map(([format, Icon]) => (
              <DropdownMenuItem key={format} onClick={() => download.mutate(format)}>
                <Icon />
                <Text id={`document.download.${format}`} />
              </DropdownMenuItem>
            ))}
          </DropdownMenuGroup>
          <DropdownMenuSeparator />
          <DropdownMenuGroup>
            <DropdownMenuLabel className="font-normal">
              <Text id="document.download.recorded" />
            </DropdownMenuLabel>
          </DropdownMenuGroup>
        </DropdownMenuContent>
      </DropdownMenu>
      {failed !== null ? (
        <div className="basis-full">
          <Notice>
            <Text
              id={messageId(`document.download.error.${failed}`, "document.download.error.other")}
            />
            {failed === "reauthentication_required" ? (
              <>
                {" "}
                <a href={REAUTH_URL}>
                  <Text id="exports.signInAgain" />
                </a>
              </>
            ) : null}
          </Notice>
        </div>
      ) : null}
    </>
  );
}
