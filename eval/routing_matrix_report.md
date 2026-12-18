# Routing matrix: the tools the agent chose per question

| scope | question | tools | result |
|---|---|---|---|
| all | who booked a meeting with me | calendar.meetings | ok |
| all | show my meeting invites | calendar.meetings | ok |
| all | who is in the JG <> AB Catchup meeting | calendar.meeting_detail | ok |
| all | do i have a meeting with janhavi | calendar.meetings | ok |
| all | cancel my 4pm meeting | calendar.meetings | ok |
| all | what meetings are left today | calendar.meetings | ok |
| all | can you book a meeting with amit tomorrow at 3pm | calendar.book_meeting | ok |
| all | send a message to amit saying the review is done | teams.send_message | ok |
| all | send the rover test plan to amit | teams.send_message | ok |
| all | send the Simulator Design for the MMX rover pdf to janhavi | teams.send_message | ok |
| all | show my messages from amit | teams.messages | ok |
| all | what did janhavi ask me | teams.messages | ok |
| all | is amit waiting on me for anything | teams.messages | ok |
| all | did i attend the JG <> AB Catchup meeting | calendar.meetings | ok |
| all | could you please explain the nasa system engineering? | index.answer, sharepoint.ask | ok |
| all | just i want to know about simulator system on MMX rover | index.answer, sharepoint.ask | ok |
| all | what does the Concept of Operations say about battery depth of discharge? | index.answer, sharepoint.ask | ok |
| all | compare active and passive suspension | index.answer, sharepoint.ask | ok |
| all | summarise the thermal design document | sharepoint.brief | ok |
| all | what are the verification phases in the systems engineering handbook | sharepoint.ask | ok |
| all | find the rover wheel design pdf | sharepoint.ask | ok |
| m365 | what is a key decision point | sharepoint.ask | ok |
| m365 | explain the rocker bogie trade off | sharepoint.ask | ok |
| all | who messaged me on teams? | teams.messages | ok |
| all | any new messages from Amit? | teams.messages | ok |
| all | what did Riley say yesterday? | teams.messages | ok |
| all | who mentioned me in teams? | teams.mentions | ok |
| all | show my personal chats | teams.chats | ok |
| all | brief me on my personal chat with Amit | teams.chats | ok |
| all | what was discussed in the rover channel | teams.messages | ok |
| all | summarise my unread chats | teams.chats | ok |
| all | what meetings do I have tomorrow? | calendar.meetings | ok |
| all | do I have any calls later today | calendar.meetings | ok |
| all | wats on my cal tmrw | calendar.meetings | ok |
| all | when is Riley free on Friday? | calendar.free_busy | ok |
| all | show open merge requests | gitlab.list_mrs | ok |
| all | why did the pipeline fail? | ops.ci_triage | ok |
| all | which requirements are not verified? | waypoint.search | ok |
| all | show change requests in waypoint | waypoint.change_requests | ok |
| all | Summarize today's brief and pending approvals | brief.daily_ops | ok |
| all | what did I miss? | notifications.check | ok |
| all | what needs my approval? | approvals.pending | ok |
| all | hi | (none) | ok |
| all | thanks | (none) | ok |
| all | what can you do? | (none) | ok |
| all | who are you | (none) | ok |
