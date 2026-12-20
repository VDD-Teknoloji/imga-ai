"use client";

import { useQuery } from "@tanstack/react-query";

import { apiRequest } from "@/lib/api-client";

// GET /admin/category-setup/pending (routes/admin/category_setup.py):
// kategori kurulumu onay bekleyen kurumlar, yalnız süper yönetici.

export const ADMIN_CATEGORY_SETUP_PENDING_KEY = ["admin-category-setup-pending"] as const;

export interface AwaitingTenant {
  tenant_id: string;
  name: string;
  slug: string;
  /** 0 ise kurumun henüz verisi yok; ilk veri geldiğinde bekleyecek. */
  waiting_batches: number;
  waiting_rows: number;
  waiting_since: string | null;
}

export function useAdminCategorySetupPending() {
  return useQuery({
    queryKey: ADMIN_CATEGORY_SETUP_PENDING_KEY,
    queryFn: async (): Promise<AwaitingTenant[]> => {
      const data = await apiRequest<{ tenants: AwaitingTenant[] }>("/admin/category-setup/pending");
      return data.tenants;
    },
    refetchInterval: 60_000,
  });
}
