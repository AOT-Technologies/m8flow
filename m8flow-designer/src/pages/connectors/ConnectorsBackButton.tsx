// SPDX-FileCopyrightText: 2026 AOT Technologies Inc.
//
// SPDX-License-Identifier: Apache-2.0

import { ChevronLeft } from 'lucide-react';
import { useNavigate } from 'react-router-dom';

import { Button } from '@/components/ui/button';

export function ConnectorsBackButton({ label, to }: { label: string; to: string }) {
  const navigate = useNavigate();

  return (
    <Button
      type="button"
      variant="outline"
      size="sm"
      className="mb-1.5 rounded-full font-semibold"
      onClick={() => navigate(to)}
    >
      <ChevronLeft className="size-3.5" strokeWidth={2} aria-hidden />
      {label}
    </Button>
  );
}
