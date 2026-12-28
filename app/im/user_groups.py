class UserGroup:
    def __init__(self, name, users):
        self.name = name
        self.users = users

    def serialize(self):
        return {
            'users': self.users,
        }
