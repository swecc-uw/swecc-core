package swecc.knowledge;

import swecc.knowledge.Event.MessageCreated;
import swecc.knowledge.Event.MessageEdited;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.time.Duration;
import java.time.OffsetDateTime;
import java.util.Locale;
import java.util.Properties;

/**
 * Reads and writes the knowledge schema over one lazily opened connection. The schema itself is
 * still owned by the Alembic migrations in services/knowledge.
 */
public final class MessageStore implements AutoCloseable {

    public enum OptInResult {
        OPTED_IN,
        OPT_IN_IGNORED,
        OPT_IN_TOO_SOON;

        public String label() {
            return name().toLowerCase(Locale.ROOT);
        }
    }

    @FunctionalInterface
    private interface Work<T> {
        T apply(Connection connection) throws SQLException;
    }

    private final String url;
    private final Properties credentials = new Properties();
    private Connection connection;

    public MessageStore(String url, String user, String password) {
        this.url = url;
        credentials.setProperty("user", user);
        credentials.setProperty("password", password);
    }

    public synchronized boolean insert(MessageCreated message) throws SQLException {
        return update(
                        """
                        INSERT INTO knowledge.message
                            (message_id, channel_id, parent_channel_id, reply_to_id, author_id,
                             content, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT (message_id) DO NOTHING\
                        """,
                        message.messageId(),
                        message.channelId(),
                        message.parentChannelId(),
                        message.replyToId(),
                        message.authorId(),
                        message.content(),
                        message.createdAt())
                == 1;
    }

    public synchronized boolean edit(MessageEdited edit) throws SQLException {
        return update(
                        """
                        UPDATE knowledge.message SET content = ?, edited_at = ?
                        WHERE message_id = ? AND (edited_at IS NULL OR edited_at < ?)\
                        """,
                        edit.content(),
                        edit.editedAt(),
                        edit.messageId(),
                        edit.editedAt())
                == 1;
    }

    public synchronized boolean delete(long messageId) throws SQLException {
        return update("DELETE FROM knowledge.message WHERE message_id = ?", messageId) == 1;
    }

    public synchronized int deleteByAuthor(long authorId) throws SQLException {
        return update("DELETE FROM knowledge.message WHERE author_id = ?", authorId);
    }

    /** Records the opt-out and purges the member's messages in one transaction. */
    public synchronized int optOut(long authorId, OffsetDateTime at) throws SQLException {
        return inTransaction(transaction -> {
            execute(
                    transaction,
                    """
                    INSERT INTO knowledge.opt_out (author_id, opted_out_at) VALUES (?, ?)
                    ON CONFLICT (author_id) DO NOTHING\
                    """,
                    authorId,
                    at);
            return execute(
                    transaction, "DELETE FROM knowledge.message WHERE author_id = ?", authorId);
        });
    }

    public synchronized OptInResult optIn(long authorId, OffsetDateTime at, Duration wait)
            throws SQLException {
        return inTransaction(transaction -> {
            OffsetDateTime optedOutAt;
            try (PreparedStatement select =
                            prepare(
                                    transaction,
                                    """
                                    SELECT opted_out_at FROM knowledge.opt_out
                                    WHERE author_id = ? FOR UPDATE\
                                    """,
                                    authorId);
                    ResultSet row = select.executeQuery()) {
                if (!row.next()) {
                    return OptInResult.OPT_IN_IGNORED;
                }
                optedOutAt = row.getObject(1, OffsetDateTime.class);
            }
            if (Duration.between(optedOutAt, at).compareTo(wait) < 0) {
                return OptInResult.OPT_IN_TOO_SOON;
            }
            execute(transaction, "DELETE FROM knowledge.opt_out WHERE author_id = ?", authorId);
            return OptInResult.OPTED_IN;
        });
    }

    public synchronized boolean isOptedOut(long authorId) throws SQLException {
        return withConnection(connection -> {
            try (PreparedStatement select =
                            prepare(
                                    connection,
                                    """
                                    SELECT EXISTS (SELECT 1 FROM knowledge.opt_out
                                                   WHERE author_id = ?)\
                                    """,
                                    authorId);
                    ResultSet row = select.executeQuery()) {
                row.next();
                return row.getBoolean(1);
            }
        });
    }

    @Override
    public synchronized void close() {
        if (connection == null) {
            return;
        }
        try {
            connection.close();
        } catch (SQLException alreadyBroken) {
            // Nothing to release: the server ends the session when the socket goes.
        }
        connection = null;
    }

    private int update(String sql, Object... arguments) throws SQLException {
        return withConnection(connection -> execute(connection, sql, arguments));
    }

    private <T> T inTransaction(Work<T> work) throws SQLException {
        return withConnection(connection -> {
            connection.setAutoCommit(false);
            T result = work.apply(connection);
            connection.commit();
            connection.setAutoCommit(true);
            return result;
        });
    }

    /**
     * After any failure the connection is dropped, which also rolls back an open transaction; the
     * next call connects again. Simpler than working out whether the old one survived.
     */
    private <T> T withConnection(Work<T> work) throws SQLException {
        if (connection == null) {
            connection = DriverManager.getConnection(url, credentials);
        }
        try {
            return work.apply(connection);
        } catch (SQLException failure) {
            close();
            throw failure;
        }
    }

    private static int execute(Connection connection, String sql, Object... arguments)
            throws SQLException {
        try (PreparedStatement statement = prepare(connection, sql, arguments)) {
            return statement.executeUpdate();
        }
    }

    private static PreparedStatement prepare(Connection connection, String sql, Object... arguments)
            throws SQLException {
        PreparedStatement statement = connection.prepareStatement(sql);
        for (int i = 0; i < arguments.length; i++) {
            statement.setObject(i + 1, arguments[i]);
        }
        return statement;
    }
}
