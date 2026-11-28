import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect, useState } from "react";
import { ErrorPanel } from "../app/pages";
import { Text } from "../i18n/Text";
import { CONTENT_QUERY, dataOf } from "./query";

/** An openapi-fetch result read as a blob. */
export type BlobResult = { data?: unknown; error?: unknown; response: Response };

export function blobOf(result: BlobResult): Blob {
  if (!(result.data instanceof Blob)) {
    dataOf({ ...result, data: undefined });
    throw new Error("not_an_image");
  }
  return result.data;
}

/**
 * A page image as an object URL. Each fetch is an audited view, so it is loaded once, and it
 * leaves memory with the component (`gcTime: 0`, the URL revoked). Keys start with
 * `"page-image"`, outside the keys that decisions invalidate, so a decision never reloads it.
 */
export function usePageImage(key: readonly unknown[], load: () => Promise<BlobResult>) {
  const image = useQuery({
    queryKey: key,
    queryFn: async () => blobOf(await load()),
    ...CONTENT_QUERY,
    gcTime: 0,
  });
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    if (!image.data) {
      return;
    }
    const objectUrl = URL.createObjectURL(image.data);
    setUrl(objectUrl);
    return () => URL.revokeObjectURL(objectUrl);
  }, [image.data]);
  return { url, error: image.isError ? image.error : null };
}

/** The page as an SVG in page pixels; overlays (regions, corners) are its children. No inline
 * styles (CSP): sizes are SVG attributes, looks are CSS classes. */
export function PageSvg({
  url,
  error,
  width,
  height,
  label,
  children,
  svgRef,
}: {
  url: string | null;
  error: unknown;
  width: number;
  height: number;
  label: string;
  children?: ReactNode;
  svgRef?: React.Ref<SVGSVGElement>;
}) {
  if (error !== null) {
    return <ErrorPanel error={error} />;
  }
  if (url === null) {
    return <Text id="app.loading" />;
  }
  return (
    <svg
      ref={svgRef}
      className="page"
      viewBox={`0 0 ${width} ${height}`}
      role="img"
      aria-label={label}
    >
      <image href={url} width={width} height={height} />
      {children}
    </svg>
  );
}
