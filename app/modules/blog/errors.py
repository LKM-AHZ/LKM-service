from app.err import NS_BLOG, ErrCode, register, register_unique_constraint


class BlogErr(ErrCode):
    SERIES_NOT_FOUND = NS_BLOG.err(1)
    COMMENT_NOT_FOUND = NS_BLOG.err(2)
    FILE_NOT_FOUND = NS_BLOG.err(4)
    SLUG_TAKEN = NS_BLOG.err(5)
    VERSION_CONFLICT = NS_BLOG.err(6)
    REVISION_NOT_FOUND = NS_BLOG.err(7)


register(
    {
        BlogErr.SERIES_NOT_FOUND: (404, "Blog series not found"),
        BlogErr.COMMENT_NOT_FOUND: (404, "Comment not found"),
        BlogErr.FILE_NOT_FOUND: (404, "Blog file not found"),
        BlogErr.SLUG_TAKEN: (409, "Blog series slug already taken"),
        BlogErr.VERSION_CONFLICT: (409, "Blog file changed; reload before saving"),
        BlogErr.REVISION_NOT_FOUND: (404, "Blog revision not found"),
    }
)
register_unique_constraint("uq_blog_series_slug", BlogErr.SLUG_TAKEN)
