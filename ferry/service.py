"""What the three services have in common, with the usual answers."""


class Service:
    overwrites = True  # can replace and delete
    takes_unplayable = True  # greyed out, and back when the licence is

    def library(self):
        """Every playlist in the account: ``{"id", "name", "public", "kind"}``, kind being mine, liked or followed."""
        raise NotImplementedError

    def playlists(self):
        """The ones you made yourself."""
        return [p for p in self.library() if p["kind"] == "mine"]

    def items(self, pid):
        """The IDs of a playlist's songs, in order."""
        raise NotImplementedError

    def tracks(self, pid):
        """A playlist's songs as ``sources.track`` rows, in order."""
        raise NotImplementedError

    def same(self, there, ids):
        """Whether the songs read back are the ones that were sent."""
        return there == ids

    def restorable(self, item):
        """Whether a song read from a playlist can be put back."""
        return True
