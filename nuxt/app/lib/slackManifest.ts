/**
 * The Slack app that posts ticket changes and has the "Create ticket" message
 * shortcut, as the manifest Slack makes an app from. JSON, because Slack's editor
 * takes it for new and existing apps alike. Keep the scopes in step with the README.
 */
export function slackManifest(requestUrl: string): string {
  return JSON.stringify({
    display_information: { name: 'Dev Tickets', description: 'Ticket updates, and tickets from messages' },
    features: {
      bot_user: { display_name: 'Dev Tickets', always_online: false },
      shortcuts: [{
        name: 'Create ticket',
        type: 'message',
        callback_id: 'create_ticket',
        description: 'File this message as a ticket',
      }],
    },
    oauth_config: {
      scopes: {
        bot: [
          'chat:write', 'chat:write.public', 'channels:read', 'groups:read',
          'commands', 'users:read', 'users:read.email',
        ],
      },
    },
    settings: {
      interactivity: { is_enabled: true, request_url: requestUrl },
      org_deploy_enabled: false,
      socket_mode_enabled: false,
      token_rotation_enabled: false,
    },
  }, null, 2)
}
