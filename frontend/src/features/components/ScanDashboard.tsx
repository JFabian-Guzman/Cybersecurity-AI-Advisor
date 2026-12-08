import { useState } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { AppLayout } from './AppLayout'
import { ConnectRepositoryForm } from './ConnectRepositoryForm'
import { ScanStatus } from './ScanStatus'

export function ScanDashboard() {
  const [scanId, setScanId] = useState('')
  const [repositoryName, setRepositoryName] = useState('')

  function handleConnected(newScanId: string, newRepositoryName: string) {
    setScanId(newScanId)
    setRepositoryName(newRepositoryName)
  }

  function handleReset() {
    setScanId('')
    setRepositoryName('')
  }

  return (
    <AppLayout>
      <Card>
        <CardHeader className="flex-row items-start justify-between gap-4">
          <div className="flex flex-col gap-1.5">
            <CardTitle>{repositoryName || 'Connect to a Repository'}</CardTitle>
          </div>
          {scanId && (
            <Button variant="default" className="shrink-0" onClick={handleReset}>
              Scan another repository
            </Button>
          )}
        </CardHeader>
        <CardContent>
          {scanId ? (
            <ScanStatus scanId={scanId} />
          ) : (
            <ConnectRepositoryForm onConnected={handleConnected} />
          )}
        </CardContent>
      </Card>
    </AppLayout>
  )
}
