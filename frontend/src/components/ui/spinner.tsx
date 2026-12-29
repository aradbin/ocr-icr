import { cn } from "cn";
import { Loader2Icon } from "lucide-react";
import { useText } from "@/i18n/Text";

function Spinner({ className, ...props }: React.ComponentProps<"svg">) {
  const text = useText();
  return (
    <Loader2Icon
      data-slot="spinner"
      role="status"
      aria-label={text("app.loading")}
      className={cn("size-4 animate-spin", className)}
      {...props}
    />
  );
}

export { Spinner };
