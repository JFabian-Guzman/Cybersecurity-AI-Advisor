import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { AppLayout } from './AppLayout'
import { ConnectRepositoryForm } from './ConnectRepositoryForm'

export function ScanDashboard() {
  return (
    <AppLayout>
      <Card>
        <CardHeader>
          <CardTitle>Connect to a Repository</CardTitle>
        </CardHeader>
        <CardContent>
          <ConnectRepositoryForm />
        </CardContent>
      </Card>
    </AppLayout>
  )
}
