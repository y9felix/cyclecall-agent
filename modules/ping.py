def setup(ctx):
    @ctx.command("ping")
    async def _ping(client, message, args):
        await client.send_message(message.chat.id, "pong", reply_to_message_id=message.id)
