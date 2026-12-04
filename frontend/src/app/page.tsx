import { headers } from "next/headers";
import SchoolForm from "./login/SchoolForm";
import Landing from "@/components/landing/Landing";
import { getTenantSubdomain } from "@/lib/config";

export default async function HomePage() {
  if (getTenantSubdomain((await headers()).get("host") || "")) {
    return <SchoolForm />;
  }
  return <Landing />;
}
