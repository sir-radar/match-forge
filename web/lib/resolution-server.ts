import "server-only";

import { adminGet } from "@/lib/admin-server";
import { parseCaseDetail, parseOverview, parseResolutionPage, type ResolutionView } from "@/lib/resolution";
import { apiQuery, type ResolutionQuery } from "@/lib/resolution-url";

export const loadOverview = () => adminGet("/v1/admin/resolution/overview", parseOverview);
export const loadCases = (view: ResolutionView, query: ResolutionQuery) => adminGet(`/v1/admin/resolution/${view}?${apiQuery(query)}`, parseResolutionPage);
export const loadCase = (key: string) => adminGet(`/v1/admin/resolution/detail?case_key=${encodeURIComponent(key)}`, (value) => parseCaseDetail(value, key));
