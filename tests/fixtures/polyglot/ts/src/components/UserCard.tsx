import React, { memo } from 'react'
import { createClient, format, type Name } from '@lib/index'

const client = createClient()

const Avatar = ({ name }: { name: Name }) => <b>{format(name)}</b>

export const UserCard = memo(({ id }: { id: string }) => {
  const handleClick = () => client.fetchUser(id)
  return (
    <div onClick={handleClick}>
      <p>Don't break { "on" } apostrophes</p>
      <Avatar name="x" />
    </div>
  )
})
