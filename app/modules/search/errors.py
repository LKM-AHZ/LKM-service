from app.err import NS_SEARCH, ErrCode, register


class SearchErr(ErrCode):
    EMPTY_QUERY = NS_SEARCH.err(1)
    INVALID_TAG = NS_SEARCH.err(2)


register(
    {
        SearchErr.EMPTY_QUERY: (422, "Search query must not be blank"),
        SearchErr.INVALID_TAG: (422, "Search tag must not be blank"),
    }
)
