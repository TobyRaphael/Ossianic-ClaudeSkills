import { UserCard } from './UserCard'
import { ApiClient, HttpTransport } from '../lib'

describe('UserCard', () => {
  it('renders', () => {
    render(<UserCard id="1" />)
  })

  it('fetches', async () => {
    const api = new ApiClient(new HttpTransport())
    await api.fetchUser('1')
  })
})
