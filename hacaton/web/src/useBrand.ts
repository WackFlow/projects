import { useEffect, useState } from "react";
import { fetchPublicConfig } from "./api";
import { type BrandLinks, FALLBACK_BRAND_LINKS, resolveBrandLinks } from "./brand";

export function useBrandLinks(): BrandLinks {
  const [links, setLinks] = useState<BrandLinks>(FALLBACK_BRAND_LINKS);

  useEffect(() => {
    let cancelled = false;
    fetchPublicConfig()
      .then((config) => {
        if (!cancelled) setLinks(resolveBrandLinks(config));
      })
      .catch(() => {
        /* остаёмся на fallback-ссылках из brand.ts */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  return links;
}
