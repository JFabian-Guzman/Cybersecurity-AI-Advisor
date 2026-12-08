import { ArrowLeft } from 'lucide-react'
import { useNavigate, useParams } from 'react-router'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { formatDateTime } from '@/lib/format-date'
import { useScanQuery } from '../api/get-scan'
import { AppLayout } from './AppLayout'
import { ScanStatus } from './ScanStatus'

export function ScanDetailPage() {
  const { scanId = '' } = useParams()
  const navigate = useNavigate()
  const { data: scan } = useScanQuery(scanId)

  return (
    <AppLayout>
      <Card>
        <CardHeader className="flex-row items-start justify-between gap-4">
          <div className="flex flex-col gap-1.5">
            <CardTitle>{scan?.repository_name ?? 'Scan'}</CardTitle>
            {scan && <CardDescription>Created {formatDateTime(scan.created_at)}</CardDescription>}
          </div>
          <Button variant="ghost" className="shrink-0" onClick={() => navigate('/')}>
            <ArrowLeft className="size-4" />
            Back
          </Button>
        </CardHeader>
        <CardContent>
          <ScanStatus key={scanId} scanId={scanId} />
        </CardContent>
      </Card>
    </AppLayout>
  )
}
