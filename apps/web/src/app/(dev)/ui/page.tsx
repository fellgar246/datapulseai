import { notFound } from "next/navigation";

import { UiCatalog } from "@/components/datapulse/ui-catalog";

export default function DevUiCatalogPage() {
  if (process.env.NODE_ENV === "production") {
    notFound();
  }
  return <UiCatalog />;
}
