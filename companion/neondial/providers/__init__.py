class ProviderError(Exception):
    pass


class Provider:
    """A music source. play()/pause() are called when you tune in/out of the station."""
    name = "base"
    game_volume = None                 # the in-game radio volume (0-100), told to us by the overlay

    async def start(self): ...
    async def stop(self): ...
    async def play(self): ...
    async def pause(self): ...
    async def set_output(self, mode): ...
    async def forget(self): ...
    async def set_game_volume(self, percent): self.game_volume = percent
    async def next(self): raise ProviderError("not supported by this provider")
    async def prev(self): raise ProviderError("not supported by this provider")
    async def playlists(self): raise ProviderError("not supported by this provider")
    async def select(self, uri, name=""): raise ProviderError("not supported by this provider")
    def state(self): return {}
