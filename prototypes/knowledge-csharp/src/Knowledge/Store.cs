using Npgsql;

namespace Knowledge;

internal enum OptInResult
{
    OptedIn,
    NotOptedOut,
    TooSoon,
}

/// <summary>
/// Reads and writes the knowledge schema. The schema itself is still owned by the Alembic
/// migrations in services/knowledge.
/// </summary>
internal sealed class MessageStore(NpgsqlDataSource database)
{
    public async Task<bool> InsertAsync(MessageCreated message, CancellationToken cancellation) =>
        await ExecuteAsync(Command("""
            INSERT INTO knowledge.message
                (message_id, channel_id, parent_channel_id, reply_to_id, author_id, content, created_at)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            ON CONFLICT (message_id) DO NOTHING
            """,
            message.MessageId, message.ChannelId, message.ParentChannelId, message.ReplyToId,
            message.AuthorId, message.Content, message.CreatedAt), cancellation) == 1;

    public async Task<bool> EditAsync(MessageEdited edit, CancellationToken cancellation) =>
        await ExecuteAsync(Command("""
            UPDATE knowledge.message SET content = $2, edited_at = $3
            WHERE message_id = $1 AND (edited_at IS NULL OR edited_at < $3)
            """,
            edit.MessageId, edit.Content, edit.EditedAt), cancellation) == 1;

    public async Task<bool> DeleteAsync(long messageId, CancellationToken cancellation) =>
        await ExecuteAsync(Command("DELETE FROM knowledge.message WHERE message_id = $1", messageId), cancellation) == 1;

    public Task<int> DeleteByAuthorAsync(long authorId, CancellationToken cancellation) =>
        ExecuteAsync(Command("DELETE FROM knowledge.message WHERE author_id = $1", authorId), cancellation);

    /// <summary>Records the opt-out and purges the member's messages in one transaction.</summary>
    public async Task<int> OptOutAsync(long authorId, DateTimeOffset at, CancellationToken cancellation)
    {
        await using var connection = await database.OpenConnectionAsync(cancellation);
        await using var transaction = await connection.BeginTransactionAsync(cancellation);
        await ExecuteAsync(Command(connection, """
            INSERT INTO knowledge.opt_out (author_id, opted_out_at) VALUES ($1, $2)
            ON CONFLICT (author_id) DO NOTHING
            """, authorId, at), cancellation);
        var removed = await ExecuteAsync(
            Command(connection, "DELETE FROM knowledge.message WHERE author_id = $1", authorId), cancellation);
        await transaction.CommitAsync(cancellation);
        return removed;
    }

    public async Task<OptInResult> OptInAsync(long authorId, DateTimeOffset at, TimeSpan wait, CancellationToken cancellation)
    {
        await using var connection = await database.OpenConnectionAsync(cancellation);
        await using var transaction = await connection.BeginTransactionAsync(cancellation);
        var optedOutAt = await ScalarAsync<DateTime?>(Command(connection,
            "SELECT opted_out_at FROM knowledge.opt_out WHERE author_id = $1 FOR UPDATE", authorId), cancellation);
        if (optedOutAt is null)
        {
            return OptInResult.NotOptedOut;
        }
        if (at - new DateTimeOffset(optedOutAt.Value) < wait)
        {
            return OptInResult.TooSoon;
        }
        await ExecuteAsync(Command(connection, "DELETE FROM knowledge.opt_out WHERE author_id = $1", authorId), cancellation);
        await transaction.CommitAsync(cancellation);
        return OptInResult.OptedIn;
    }

    public Task<bool> IsOptedOutAsync(long authorId, CancellationToken cancellation) =>
        ScalarAsync<bool>(Command(
            "SELECT EXISTS (SELECT 1 FROM knowledge.opt_out WHERE author_id = $1)", authorId), cancellation);

    private NpgsqlCommand Command(string sql, params ReadOnlySpan<object?> values) =>
        WithParameters(database.CreateCommand(sql), values);

    private static NpgsqlCommand Command(NpgsqlConnection connection, string sql, params ReadOnlySpan<object?> values) =>
        WithParameters(new NpgsqlCommand(sql, connection), values);

    // Positional parameters, bound to $1, $2, ... in order.
    private static NpgsqlCommand WithParameters(NpgsqlCommand command, ReadOnlySpan<object?> values)
    {
        foreach (var value in values)
        {
            command.Parameters.Add(new NpgsqlParameter { Value = value ?? DBNull.Value });
        }
        return command;
    }

    private static async Task<int> ExecuteAsync(NpgsqlCommand command, CancellationToken cancellation)
    {
        await using (command)
        {
            return await command.ExecuteNonQueryAsync(cancellation);
        }
    }

    private static async Task<T> ScalarAsync<T>(NpgsqlCommand command, CancellationToken cancellation)
    {
        await using (command)
        {
            return (T)(await command.ExecuteScalarAsync(cancellation))!;
        }
    }
}

internal static class OptInResultNames
{
    /// <summary>The outcome the Python service logs for this result.</summary>
    public static string LogName(this OptInResult result) => result switch
    {
        OptInResult.OptedIn => "opted_in",
        OptInResult.NotOptedOut => "opt_in_ignored",
        OptInResult.TooSoon => "opt_in_too_soon",
        _ => throw new ArgumentOutOfRangeException(nameof(result), result, null),
    };
}
