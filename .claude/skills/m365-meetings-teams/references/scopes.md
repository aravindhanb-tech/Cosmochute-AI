# Delegated Graph scopes -> what the meetings/Teams skill can read

| Capability | Any of these scopes | Tools |
|---|---|---|
| calendar | Calendars.Read, Calendars.ReadBasic | calendar.meetings, calendar.bookings, calendar.meeting_detail |
| chats | Chat.ReadBasic, Chat.Read | teams.messages, teams.mentions (chats, meeting chats) |
| chat_messages | Chat.Read | message bodies, @mentions, meeting chat in meeting details |
| teams | Team.ReadBasic.All | teams.directory |
| channel_messages | ChannelMessage.Read.All | channel messages and channel @mentions |

A missing scope means that part is skipped cleanly; the answer says which permission would add it.
